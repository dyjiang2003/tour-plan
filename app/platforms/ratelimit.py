"""平台限速器:固定间隔 + 随机抖动 + 每日上限。

目的是把请求节奏控制在接近人工操作的范围内,降低触发平台风控、
导致用户账号被限制的概率。单平台并发恒为 1。
"""
import asyncio
import json
import random
import time
from datetime import date
from pathlib import Path


class RateLimitExceeded(Exception):
    """当日已达上限,为保护账号应停止该平台当天的一切请求。"""


class RateLimiter:
    def __init__(
        self,
        state_file: Path,
        min_interval: float = 5.0,
        max_interval: float = 15.0,
        max_per_day: int = 200,
    ):
        self.state_file = state_file
        self.min_interval = min_interval
        self.max_interval = max_interval
        self.max_per_day = max_per_day
        self._locks: dict[str, asyncio.Lock] = {}
        self._last: dict[str, float] = {}
        self._counts = self._load_counts()

    def _load_counts(self) -> dict:
        try:
            data = json.loads(self.state_file.read_text())
            if data.get("date") == date.today().isoformat():
                return data.get("counts", {})
        except Exception:
            pass
        return {}

    def _save_counts(self) -> None:
        try:
            self.state_file.write_text(
                json.dumps(
                    {"date": date.today().isoformat(), "counts": self._counts},
                    ensure_ascii=False,
                )
            )
        except Exception:
            pass  # 计数持久化失败不阻断流程

    def used_today(self, platform: str) -> int:
        return self._counts.get(platform, 0)

    async def acquire(self, platform: str) -> None:
        """每次平台请求前调用;超限抛 RateLimitExceeded,否则按需等待后放行。"""
        lock = self._locks.setdefault(platform, asyncio.Lock())
        async with lock:  # 单平台并发 = 1
            count = self._counts.get(platform, 0)
            if count >= self.max_per_day:
                raise RateLimitExceeded(
                    f"平台 {platform} 今日已达 {self.max_per_day} 次请求上限,"
                    f"为保护账号已暂停,明天自动恢复"
                )
            last = self._last.get(platform)
            if last is not None:
                wait = random.uniform(self.min_interval, self.max_interval) - (
                    time.monotonic() - last
                )
                if wait > 0:
                    await asyncio.sleep(wait)
            self._last[platform] = time.monotonic()
            self._counts[platform] = count + 1
            self._save_counts()
