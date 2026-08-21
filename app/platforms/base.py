"""平台插件基类。

内容型插件(马蜂窝/知乎/小红书)实现与 SearchProvider 相同的 search() 接口;
数据型插件(12306)自定义查询接口,不继承本类。
"""
from app.search.base import SearchProvider

# 平台插件共用的浏览器 UA
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


class PlatformError(Exception):
    """平台访问失败(反爬、网络、解析变更等)。调用方应容忍并继续。"""


class NotLoggedInError(PlatformError):
    """缺少有效登录态。消息中应提示用户运行 python -m app.platforms.login <平台>。"""


class PlatformProvider(SearchProvider):
    """内容型平台插件基类。"""

    name: str = ""           # 标识,如 "xhs"
    display_name: str = ""   # 展示名,如 "小红书"
    requires_login: bool = False
