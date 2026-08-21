"""12306 火车票查询:免登录公开接口,真实车次/票价/余票。

仅发起只读查询,不涉及任何用户账号,无封号风险。
"""
import json
import re
from datetime import date, timedelta
from pathlib import Path

import httpx
from pydantic import BaseModel

from app.config import Settings

from .base import PlatformError
from .ratelimit import RateLimiter

_STATION_JS = "https://kyfw.12306.cn/otn/resources/js/framework/station_name.js"
_INIT_URL = "https://kyfw.12306.cn/otn/leftTicket/init"
_QUERY_URLS = (
    "https://kyfw.12306.cn/otn/leftTicket/queryG",
    "https://kyfw.12306.cn/otn/leftTicket/query",
)
_PRICE_URL = "https://kyfw.12306.cn/otn/leftTicket/queryTicketPrice"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/javascript, */*; q=0.01",
}

# queryTicketPrice 返回的席别码 → 席别名
_SEAT_NAMES = {
    "A9": "商务座", "P": "特等座", "M": "一等座", "O": "二等座",
    "A6": "高级软卧", "A4": "软卧", "F": "动卧", "A3": "硬卧",
    "A2": "软座", "A1": "硬座", "WZ": "无座",
}

# 余票结果中的字段下标 → 席别名
_AVAIL_FIELDS = [
    (32, "商务座"), (31, "一等座"), (30, "二等座"),
    (21, "高级软卧"), (23, "软卧"), (33, "动卧"),
    (28, "硬卧"), (24, "软座"), (29, "硬座"), (26, "无座"),
]

_MAX_QUERY_AHEAD = timedelta(days=14)  # 12306 预售期约 15 天

_HIGH_SPEED_PREFIXES = ("G", "D", "C")  # 高铁/动车/城际车次前缀


def _duration_minutes(duration: str) -> int:
    """历时 HH:MM → 分钟,用于排序;解析失败排到最后。"""
    try:
        h, m = duration.split(":")
        return int(h) * 60 + int(m)
    except ValueError:
        return 99999


class TrainOption(BaseModel):
    train_no: str           # 车次,如 G7501
    from_station: str
    to_station: str
    depart_time: str        # HH:MM
    arrive_time: str
    duration: str           # 历时,如 04:25
    is_high_speed: bool = False  # G/D/C 开头的高铁动车
    seat_prices: dict[str, str] = {}
    seat_availability: dict[str, str] = {}


class Rail12306Provider:
    """数据型插件:不实现文本搜索接口,由 planner 直接调用。"""

    name = "p12306"
    display_name = "12306"
    requires_login = False

    def __init__(self, settings: Settings, limiter: RateLimiter):
        self.settings = settings
        self.limiter = limiter
        self._stations: dict[str, str] | None = None
        self._cache_file = Path(".cache/station_codes.json")

    async def query_trains(
        self,
        from_city: str,
        to_city: str,
        train_date: date,
        max_results: int = 5,
    ) -> list[TrainOption]:
        await self._ensure_stations()
        from_code = self._resolve(from_city)
        to_code = self._resolve(to_city)
        if train_date > date.today() + _MAX_QUERY_AHEAD:
            train_date = date.today() + _MAX_QUERY_AHEAD  # 超出预售期,钳到可查日期

        async with httpx.AsyncClient(
            timeout=20, headers=_HEADERS, follow_redirects=True
        ) as client:
            await self.limiter.acquire(self.name)
            await client.get(_INIT_URL)  # 拿基础 cookie(无需登录)
            rows = await self._query_direct_or_nearby(
                client, from_city, to_city, from_code, to_code, train_date
            )
            parsed = self._parse(rows, from_city, to_city, max_results)
            for train, raw in parsed:
                await self._fill_price(client, train, raw, train_date)
            return [t for t, _ in parsed]

    async def _query(
        self,
        client: httpx.AsyncClient,
        from_code: str,
        to_code: str,
        train_date: date,
    ) -> list[list[str]]:
        params = {
            "leftTicketDTO.train_date": train_date.isoformat(),
            "leftTicketDTO.from_station": from_code,
            "leftTicketDTO.to_station": to_code,
            "purpose_codes": "ADULT",
        }
        last_err: PlatformError | None = None
        for url in _QUERY_URLS:
            try:
                await self.limiter.acquire(self.name)
                resp = await client.get(
                    url, params=params, headers={"Referer": _INIT_URL}
                )
                payload = resp.json()
                if payload.get("status") and "result" in payload.get("data", {}):
                    return [r.split("|") for r in payload["data"]["result"]]
                last_err = PlatformError(
                    f"12306 返回异常: {payload.get('messages') or '未知'}"
                )
            except (httpx.HTTPError, ValueError) as e:
                last_err = PlatformError(f"12306 查询失败: {e}")
        raise last_err or PlatformError("12306 查询失败")

    async def _query_direct_or_nearby(
        self,
        client: httpx.AsyncClient,
        from_city: str,
        to_city: str,
        from_code: str,
        to_code: str,
        train_date: date,
    ) -> list[list[str]]:
        """直达失败或无结果时,用相邻大站名(如 上海→上海虹桥)再查一层,不做中转方案。"""
        err: PlatformError | None = None
        try:
            rows = await self._query(client, from_code, to_code, train_date)
            if rows:
                return rows
        except PlatformError as e:
            err = e
        for alt_from, alt_to in self._nearby_pairs(
            from_city, to_city, from_code, to_code
        ):
            try:
                rows = await self._query(client, alt_from, alt_to, train_date)
                if rows:
                    return rows
            except PlatformError:
                continue
        if err:
            raise err
        return []

    def _nearby_pairs(
        self, from_city: str, to_city: str, from_code: str, to_code: str
    ) -> list[tuple[str, str]]:
        """相邻候选站组合:城市名前缀匹配到的其他站,每端最多取 3 个,只换一端。

        高铁车次多发自 虹桥/东 等大站,排序时优先(如 上海→上海虹桥)。
        """
        assert self._stations is not None

        def candidates(city: str, current: str) -> list[str]:
            names = sorted(
                (n for n in self._stations if n.startswith(city)),
                key=lambda n: ("虹桥" not in n and not n.endswith("东"), len(n)),
            )
            return [self._stations[n] for n in names if self._stations[n] != current][:3]

        pairs = [(c, to_code) for c in candidates(from_city, from_code)]
        pairs += [(from_code, c) for c in candidates(to_city, to_code)]
        return pairs

    @staticmethod
    def _parse(
        rows: list[list[str]], from_city: str, to_city: str, max_results: int
    ) -> list[tuple[TrainOption, list[str]]]:
        parsed = []
        for r in rows:
            if len(r) < 36:
                continue
            avail = {
                name: r[idx]
                for idx, name in _AVAIL_FIELDS
                if idx < len(r) and r[idx] and r[idx] != "无"
            }
            train = TrainOption(
                train_no=r[3],
                from_station=from_city,
                to_station=to_city,
                depart_time=r[8],
                arrive_time=r[9],
                duration=r[10],
                is_high_speed=r[3].startswith(_HIGH_SPEED_PREFIXES),
                seat_availability=avail,
            )
            parsed.append((train, r))
        # 高铁动车优先,组内按历时短到长排
        parsed.sort(key=lambda t: (not t[0].is_high_speed, _duration_minutes(t[0].duration)))
        return parsed[:max_results]

    async def _fill_price(
        self,
        client: httpx.AsyncClient,
        train: TrainOption,
        raw: list[str],
        train_date: date,
    ) -> None:
        try:
            params = {
                "train_no": raw[2],
                "from_station_no": raw[16],
                "to_station_no": raw[17],
                "seat_types": raw[35],
                "train_date": train_date.isoformat(),
            }
            await self.limiter.acquire(self.name)
            resp = await client.get(
                _PRICE_URL, params=params, headers={"Referer": _INIT_URL}
            )
            data = resp.json().get("data") or {}
            train.seat_prices = {
                name: data[code] for code, name in _SEAT_NAMES.items() if data.get(code)
            }
        except Exception:
            pass  # 票价缺失不阻断,车次与余票信息仍在

    async def _ensure_stations(self) -> None:
        if self._stations is not None:
            return
        if self._cache_file.exists():
            try:
                self._stations = json.loads(self._cache_file.read_text())
                return
            except Exception:
                pass
        async with httpx.AsyncClient(timeout=20, headers=_HEADERS) as client:
            resp = await client.get(_STATION_JS)
        stations = {
            m.group(2): m.group(3)
            for m in re.finditer(r"@([^|@]+)\|([^|]+)\|([A-Z]+)\|", resp.text)
        }
        if not stations:
            raise PlatformError("12306 车站表拉取失败")
        self._stations = stations
        try:
            self._cache_file.parent.mkdir(parents=True, exist_ok=True)
            self._cache_file.write_text(json.dumps(stations, ensure_ascii=False))
        except Exception:
            pass  # 缓存失败仅影响下次启动速度

    def _resolve(self, city: str) -> str:
        assert self._stations is not None
        city = city.strip()
        if city in self._stations:
            return self._stations[city]
        candidates = sorted(
            (n for n in self._stations if n.startswith(city)), key=len
        )
        if candidates:
            return self._stations[candidates[0]]
        raise PlatformError(f"未找到车站: {city}(可尝试输入完整站名,如 杭州东)")
