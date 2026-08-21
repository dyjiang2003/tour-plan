"""对话式规划引擎:多轮对话收集 TravelRequest 槽位,凑齐后交给现有生成管线。

交互风格参考『圆周旅迹』:每轮只问一个关键问题、解释为什么问、
给 2-4 个快捷回复、对没概念的用户主动给背景知识和具体可选方案。

模型输出契约:正文(给用户看的文字)换行后 <<<JSON>>>{...};分隔符前的
正文可流式推给用户,JSON 部分解析出 slots / ready / recommend_places。
"""
import inspect
import json
import logging
import re
from datetime import date

from app.config import Settings
from app.llm.base import LLMProvider
from app.models.chat import ChatSlots, ChatTurnOut, PlaceCard
from app.models.request import TravelRequest

from .planner import _extract_json

logger = logging.getLogger(__name__)

# 用户没给预算时的兜底值,保证 TravelRequest 校验通过
_DEFAULT_BUDGET = 5000.0

# 正文与 JSON 的分隔符:正文流式输出,出现该标记后内容进缓冲待解析
_JSON_SEP = "<<<JSON>>>"

# 命中即视为复杂轮,走高级模型(fast=False)
_COMPLEX_RE = re.compile(r"对比|比较|区别|调研|详细|深度|小众|推荐|为什么|攻略|行程|规划|安排")

_WEEKDAYS = "一二三四五六日"

_SYSTEM_PROMPT = """你是一名耐心的旅行导游,通过多轮对话帮用户规划旅行。
输出格式:先写『正文』(本轮对用户说的话),然后另起一行输出 <<<JSON>>>,紧接着输出一个 JSON 对象,结构如下:
{
  "suggested_replies": ["2-4 个快捷回复,方便用户一键选择"],
  "slots": {
    "departure": null, "destinations": null, "return_to": null,
    "budget": null, "days": null, "preferences": null,
    "travelers": null, "trip_type": null, "start_date": null
  },
  "ready": false,
  "recommend_places": [{"name": "具体地点名", "subtitle": "一句话亮点"}]
}
规则:
- 正文是给用户看的文字,口吻像耐心导游,简洁亲切,不要太长;
  正文里不要出现 JSON,也不要出现 <<<JSON>>> 标记;
- slots 只填用户已经明确给出的信息,未知的保持 null;destinations 是字符串数组;
  start_date 用 YYYY-MM-DD 格式;budget 为数字(元);days、travelers 为整数;
- 每轮只问一个关键问题,并解释『为什么这个重要』;
- 按顺序收集:出发地 → 目的地 → 天数 → 预算 → 偏好/人数/日期等补充信息;
- 用户说『不知道/没定/随便』时,不要追问,直接给出 2-3 个具体可选方案
  (如近期合适的周末、交通方式的利弊、大致预算区间),并说明可以跳过;
- 预算/偏好/人数/日期用户说不清时,主动给出建议值并说明可以直接采用;
- 当出发地、目的地、天数三项都明确后,先用一段话总结全部需求请用户确认;
  只有用户确认后才把 ready 置为 true,否则一律 false;
- recommend_places(重要,有阶段要求):只有在进入具体行程/景点/方案讨论后
  (即开始帮用户规划玩什么、对比景点、给可选路线时),正文里点名推荐的
  具体景点/地点才逐一列入 recommend_places,同样的名称与一句话副标题,
  不得遗漏、最多 6 个;还在收集基础信息阶段(谈出发地、预算、天数、人数等)
  时,即使正文举例提到地名,也一律给 [];
- 混合交通引导:目的地属于景点分散、适合自驾的类型(如大理、川西、云南环线、
  新疆、青海、内蒙古等)时,在确定大交通(飞抵/火车抵达的城市)后,主动问一轮
  『到当地后打算租车/包车,还是公共交通?』,并简要解释利弊
  (景点分散程度、山路情况、时间灵活度);用户选择后,把结论以简短文字并入
  slots.preferences(如『当地租车自驾』『当地包车』『当地公共交通』);
  确认当地租车/包车后,后续行程建议按自驾节奏提(顺路串联、留足驾驶时间)。"""

# JSON 解析失败降级时的通用快捷回复
_FALLBACK_SUGGESTIONS = ["帮我推荐目的地", "周末短途游", "重新开始"]

# 开场白兜底文案(LLM 输出不可解析时使用)
_FALLBACK_OPENING = (
    "你好,我是你的旅行规划助手!先问第一个问题:这次旅行你打算从哪里出发?"
    "确定出发地后,我才能帮你查交通和票价。"
)

# 开场白解析成功但缺快捷回复时的兜底选项
_OPENING_SUGGESTIONS = ["上海出发", "北京出发", "广州出发"]


def _system_prompt() -> str:
    """在 system prompt 开头注入当前时间;每次调用现算,长驻进程不缓存。"""
    today = date.today()
    return f"【当前时间】{today.isoformat()} 星期{_WEEKDAYS[today.weekday()]}\n\n{_SYSTEM_PROMPT}"


def _is_complex(message: str) -> bool:
    """启发式路由:长消息或命中复杂意图关键词 → 高级模型(fast=False)。"""
    return len(message) > 30 or bool(_COMPLEX_RE.search(message))


def _accepts_fast(fn) -> bool:
    """判断 LLM 实现是否支持 fast 参数(契约未落地时优雅回退)。"""
    try:
        return "fast" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _split_output(content: str) -> tuple[str, dict | None]:
    """拆分『正文 + <<<JSON>>>{...}』,返回 (正文, 数据)。

    无分隔符时兼容旧的纯 JSON 输出;JSON 非法时 data 为 None,走降级。
    """
    if _JSON_SEP in content:
        body, _, raw = content.partition(_JSON_SEP)
        data = _extract_json(raw)
        if data is not None:
            return body.strip(), data
        # 分隔符在但 JSON 非法:降级,全文当 reply
        return content.strip(), None
    legacy = _extract_json(content)
    if isinstance(legacy, dict) and "reply" in legacy:
        return str(legacy.get("reply", "")).strip(), legacy
    return content.strip(), None


class ChatEngine:
    """按 session_id 维护对话历史与槽位,驱动 LLM 逐轮收集需求。"""

    def __init__(self, settings: Settings, llm: LLMProvider, image_resolver=None):
        self.settings = settings
        self.llm = llm
        # 推荐地点图片解析器(ImageResolver 契约,未接入时为 None)
        self.image_resolver = image_resolver
        # session_id -> {"history": [{"role", "content"}], "slots": ChatSlots}
        self._sessions: dict[str, dict] = {}

    def _session(self, session_id: str) -> dict:
        """取会话状态,不存在则新建。"""
        return self._sessions.setdefault(
            session_id, {"history": [], "slots": ChatSlots()}
        )

    @staticmethod
    def _merge_slots(slots: ChatSlots, data: dict) -> None:
        """把模型本轮给出的槽位合并进累计槽位:非 None 新值覆盖旧值,不丢历史。"""
        raw = data.get("slots")
        if not isinstance(raw, dict):
            return
        try:
            new = ChatSlots(**{k: v for k, v in raw.items() if k in ChatSlots.model_fields})
        except Exception:
            logger.warning("槽位校验失败,本轮 slots 忽略:%s", raw)
            return
        for field, value in new.model_dump().items():
            if value is not None:
                setattr(slots, field, value)

    def _format_user_prompt(self, session: dict) -> str:
        """把累计槽位 + 对话历史拼成 user 消息发给模型。"""
        parts = [
            "=== 已收集的信息 ===",
            json.dumps(session["slots"].model_dump(), ensure_ascii=False),
            "",
            "=== 对话历史 ===",
        ]
        for msg in session["history"]:
            role = "用户" if msg["role"] == "user" else "你"
            parts.append(f"{role}:{msg['content']}")
        parts.append("")
        parts.append("请根据以上对话,先输出正文,再输出 <<<JSON>>> 与本轮 JSON。")
        return "\n".join(parts)

    async def _chat(self, system: str, user: str, fast: bool) -> str:
        """调用 LLM;旧实现不支持 fast 参数时自动回退。"""
        if _accepts_fast(self.llm.chat):
            return await self.llm.chat(system, user, fast=fast)
        return await self.llm.chat(system, user)

    async def _build_turn(
        self, session: dict, content: str, fallback_suggestions: list[str]
    ) -> ChatTurnOut:
        """解析模型输出为 ChatTurnOut:合并槽位、填地点卡;解析失败走降级。"""
        body, data = _split_output(content)
        if data is None:
            # 降级:全文当回复,槽位不变,ready=False
            logger.warning("对话输出解析失败,走降级路径")
            return ChatTurnOut(
                reply=body,
                suggested_replies=list(_FALLBACK_SUGGESTIONS),
                ready=False,
            )
        self._merge_slots(session["slots"], data)
        suggestions = data.get("suggested_replies")
        if not isinstance(suggestions, list) or not suggestions:
            suggestions = fallback_suggestions
        return ChatTurnOut(
            reply=body or str(data.get("reply", "")).strip(),
            suggested_replies=[str(s) for s in suggestions][:4],
            ready=bool(data.get("ready")),
            cards=await self._cards_for(data, session["slots"]),
        )

    async def _cards_for(self, data: dict, slots: ChatSlots) -> list[PlaceCard]:
        """把模型给的 recommend_places 经图片解析器填成地点卡。

        骨架保底:解析器为 None 或取图全失败时,仍按 recommend_places 原样
        输出 PlaceCard(image_url=''),前端必有占位卡可渲染;
        仅当字段缺失、非列表或过滤后为空时才返回 []。
        """
        places = data.get("recommend_places")
        if not isinstance(places, list):
            return []
        places = [p for p in places if isinstance(p, dict) and p.get("name")][:6]
        if not places:
            return []
        photos: list[dict] = []
        if self.image_resolver is not None:
            city = slots.destinations[0] if slots.destinations else ""
            try:
                photos = await self.image_resolver.photos_for(places, city=city) or []
            except Exception:
                logger.warning("图片解析失败,地点卡降级为无图")
                photos = []
        cards = []
        for i, p in enumerate(places):
            photo = photos[i] if i < len(photos) and isinstance(photos[i], dict) else {}
            cards.append(PlaceCard(
                title=str(photo.get("title") or p.get("name")),
                subtitle=str(photo.get("subtitle") or p.get("subtitle") or ""),
                image_url=str(photo.get("image_url") or ""),
                url=str(photo.get("url") or ""),
            ))
        return cards

    def _finish_turn(self, session: dict, out: ChatTurnOut) -> ChatTurnOut:
        """把助手回复记入历史,并按硬性门槛修正 ready 后返回。"""
        session["history"].append({"role": "assistant", "content": out.reply})
        slots = session["slots"]
        out.slots = slots
        # ready 硬性门槛:模型确认 + 出发地/目的地/天数三项齐全
        core_ready = bool(slots.departure and slots.destinations and slots.days)
        out.ready = out.ready and core_ready
        return out

    async def reply(self, session_id: str, user_message: str) -> ChatTurnOut:
        """处理一轮用户消息,返回回复与累计槽位。"""
        session = self._session(session_id)
        session["history"].append({"role": "user", "content": user_message})
        content = await self._chat(
            _system_prompt(),
            self._format_user_prompt(session),
            fast=not _is_complex(user_message),
        )
        out = await self._build_turn(session, content, _FALLBACK_SUGGESTIONS)
        return self._finish_turn(session, out)

    async def reply_stream(self, session_id: str, message: str):
        """流式版 reply:正文逐段推 token 事件,末尾推完整 turn 事件。

        yield 序列:多个 {"event": "token", "data": {"text": str}},
        最后一个 {"event": "turn", "data": ChatTurnOut.model_dump()}。
        """
        session = self._session(session_id)
        session["history"].append({"role": "user", "content": message})
        system = _system_prompt()
        user = self._format_user_prompt(session)
        fast = not _is_complex(message)

        chat_stream = getattr(self.llm, "chat_stream", None)
        if callable(chat_stream):
            kwargs = {"fast": fast} if _accepts_fast(chat_stream) else {}
            chunks = chat_stream(system, user, **kwargs)
        else:
            chunks = self._one_shot(system, user, fast)

        full = ""
        sent = 0  # 已作为 token 推出的正文字符数
        sep_found = False
        async for chunk in chunks:
            full += chunk
            if sep_found:
                continue
            idx = full.find(_JSON_SEP)
            if idx >= 0:
                sep_found = True
                limit = idx
            else:
                # 没找到分隔符时留尾 len(sep)-1 个字符不发,防止分隔符跨 chunk 被切开
                limit = max(sent, len(full) - (len(_JSON_SEP) - 1))
            if limit > sent:
                yield {"event": "token", "data": {"text": full[sent:limit]}}
                sent = limit
        if not sep_found and sent < len(full):
            # 流结束仍无分隔符:留尾的字符补发,保证正文完整
            yield {"event": "token", "data": {"text": full[sent:]}}

        out = await self._build_turn(session, full, _FALLBACK_SUGGESTIONS)
        out = self._finish_turn(session, out)
        yield {"event": "turn", "data": out.model_dump()}

    async def _one_shot(self, system: str, user: str, fast: bool):
        """旧 LLM 无 chat_stream 时的回退:一次性输出当单个 chunk。"""
        yield await self._chat(system, user, fast)

    async def opening(self, session_id: str) -> ChatTurnOut:
        """生成开场白:欢迎语 + 第一个问题(出发地);恒用快速模型。"""
        session = self._session(session_id)
        content = await self._chat(
            _system_prompt(),
            "对话刚开始,还没有任何历史。请输出开场白:"
            "欢迎用户,并问第一个关键问题——出发地,解释为什么它重要,给出快捷回复示例。",
            fast=True,
        )
        out = await self._build_turn(session, content, _OPENING_SUGGESTIONS)
        if not out.reply:
            out.reply = _FALLBACK_OPENING
        out.ready = False
        return self._finish_turn(session, out)

    def get_request(self, session_id: str) -> TravelRequest | None:
        """槽位满足条件时组装 TravelRequest,否则返回 None。

        条件:出发地、目的地、天数三项明确。return_to 默认=departure,
        travelers 默认 1,预算未给时用兜底值保证校验通过。
        """
        session = self._sessions.get(session_id)
        if not session:
            return None
        slots = session["slots"]
        if not (slots.departure and slots.destinations and slots.days):
            return None
        start_date = None
        if slots.start_date:
            try:
                start_date = date.fromisoformat(slots.start_date)
            except ValueError:
                logger.warning("start_date 格式非法,忽略:%s", slots.start_date)
        return TravelRequest(
            departure=slots.departure,
            destinations=slots.destinations,
            return_to=slots.return_to or slots.departure,
            budget=slots.budget or _DEFAULT_BUDGET,
            days=slots.days,
            preferences=slots.preferences or "",
            travelers=slots.travelers or 1,
            trip_type=slots.trip_type or "",
            start_date=start_date,
        )
