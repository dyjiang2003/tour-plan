"""按 ENABLED_PLATFORMS 装配平台插件;统一持有 CookieStore 与 RateLimiter。"""
from pathlib import Path

from app.config import Settings

from .amap import AmapProvider
from .base import PlatformProvider
from .cookies import CookieStore
from .p12306 import Rail12306Provider
from .ratelimit import RateLimiter
from .xiaohongshu import XiaohongshuProvider
from .zhihu import ZhihuProvider

# (标识, 展示名, 是否需要登录)——API 状态展示用,也用于发现未知平台名
_KNOWN = [
    ("p12306", "12306 火车票", False),
    ("zhihu", "知乎", True),
    ("xhs", "小红书", True),
    ("amap", "高德地图", False),  # 免登录,但需 amap_api_key
]


class PlatformRegistry:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = CookieStore(settings.secrets_dir, settings.cookie_encryption_key)
        self.limiter = RateLimiter(
            Path(settings.secrets_dir) / "ratelimit.json",
            settings.platform_min_interval_seconds,
            settings.platform_max_interval_seconds,
            settings.platform_max_requests_per_day,
        )
        self.enabled = [
            p.strip() for p in settings.enabled_platforms.split(",") if p.strip()
        ]

    def content_providers(self) -> list[PlatformProvider]:
        """启用的内容型插件;需登录但无 cookie 的平台自动跳过(状态里可见)。"""
        providers: list[PlatformProvider] = []
        for name in self.enabled:
            if name == "zhihu" and self.store.exists("zhihu"):
                providers.append(
                    ZhihuProvider(self.settings, self.limiter, self.store)
                )
            elif name == "xhs" and self.store.exists("xhs"):
                providers.append(
                    XiaohongshuProvider(self.settings, self.limiter, self.store)
                )
        return providers

    def rail_provider(self) -> Rail12306Provider | None:
        if "p12306" in self.enabled:
            return Rail12306Provider(self.settings, self.limiter)
        return None

    def amap_provider(self) -> AmapProvider | None:
        """有 amap_api_key 才返回实例;不受 enabled_platforms 控制。"""
        if self.settings.amap_api_key:
            return AmapProvider(self.settings, self.limiter)
        return None

    def status(self) -> list[dict]:
        """各平台启用/登录态/今日用量(不含任何 cookie 内容)。"""
        rows = []
        for name, display, needs_login in _KNOWN:
            if name == "amap":
                # 免登录,key 即"可用"标志;不受 enabled_platforms 控制
                rows.append(
                    {
                        "name": name,
                        "display_name": display,
                        "enabled": bool(self.settings.amap_api_key),
                        "requires_login": needs_login,
                        "logged_in": bool(self.settings.amap_api_key),
                        "requests_today": self.limiter.used_today(name),
                    }
                )
                continue
            rows.append(
                {
                    "name": name,
                    "display_name": display,
                    "enabled": name in self.enabled,
                    "requires_login": needs_login,
                    "logged_in": (self.store.exists(name) if needs_login else None),
                    "requests_today": self.limiter.used_today(name),
                }
            )
        return rows
