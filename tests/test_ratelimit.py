"""RateLimiter:固定间隔等待与每日上限(用小间隔,离线可跑)。"""
import asyncio
import time

import pytest

from app.platforms.ratelimit import RateLimiter, RateLimitExceeded


def _limiter(tmp_path, **kw) -> RateLimiter:
    base = dict(min_interval=0.05, max_interval=0.08, max_per_day=100)
    base.update(kw)
    return RateLimiter(tmp_path / "ratelimit.json", **base)


def test_first_acquire_no_wait(tmp_path):
    async def run():
        limiter = _limiter(tmp_path)
        start = time.monotonic()
        await limiter.acquire("zhihu")
        assert time.monotonic() - start < 0.05

    asyncio.run(run())


def test_second_acquire_waits_min_interval(tmp_path):
    async def run():
        limiter = _limiter(tmp_path)
        await limiter.acquire("zhihu")
        start = time.monotonic()
        await limiter.acquire("zhihu")
        assert time.monotonic() - start >= limiter.min_interval

    asyncio.run(run())


def test_daily_limit_raises(tmp_path):
    async def run():
        limiter = _limiter(tmp_path, min_interval=0, max_interval=0, max_per_day=2)
        await limiter.acquire("xhs")
        await limiter.acquire("xhs")
        with pytest.raises(RateLimitExceeded):
            await limiter.acquire("xhs")

    asyncio.run(run())


def test_used_today_counts_per_platform(tmp_path):
    async def run():
        limiter = _limiter(tmp_path, min_interval=0, max_interval=0)
        await limiter.acquire("zhihu")
        await limiter.acquire("zhihu")
        await limiter.acquire("xhs")
        assert limiter.used_today("zhihu") == 2
        assert limiter.used_today("xhs") == 1
        assert limiter.used_today("p12306") == 0

    asyncio.run(run())


def test_counts_persisted_to_state_file(tmp_path):
    async def run():
        limiter = _limiter(tmp_path, min_interval=0, max_interval=0)
        await limiter.acquire("zhihu")

    asyncio.run(run())
    # 同日重新加载应恢复计数
    assert _limiter(tmp_path).used_today("zhihu") == 1
