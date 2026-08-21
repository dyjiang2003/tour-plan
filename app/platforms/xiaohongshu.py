"""小红书:Playwright + 用户 cookie(经 python -m app.platforms.login xhs 扫码获得)。

安全约定:
- 只做搜索与浏览(只读),绝不发布/点赞/评论/关注;
- cookie 只注入 xiaohongshu.com 域名,不出域;
- 登录失效时抛出明确提示,不自动重试登录;
- 所有页面操作经 RateLimiter 限速,模拟人工节奏。
"""
from urllib.parse import quote

from app.config import Settings
from app.search.base import SearchResult

from .base import (
    BROWSER_UA,
    NotLoggedInError,
    PlatformError,
    PlatformProvider,
)
from .cookies import CookieStore, redact
from .ratelimit import RateLimiter

_SEARCH_URL = (
    "https://www.xiaohongshu.com/search_result?keyword={kw}&source=web_explore_feed"
)

# 从搜索结果卡片提取信息的 JS(避免在 Python 里逐元素 await,减少往返)
_EXTRACT_JS = """els => els.slice(0, %d).map(el => {
    const a = el.querySelector('a.cover') || el.querySelector('a');
    const t = el.querySelector('.title');
    const author = el.querySelector('.author .name') || el.querySelector('.name');
    const like = el.querySelector('.like-wrapper .count') || el.querySelector('.count');
    return {
        href: a ? a.getAttribute('href') : '',
        title: t ? t.textContent.trim() : '',
        author: author ? author.textContent.trim() : '',
        likes: like ? like.textContent.trim() : ''
    };
})"""

_NOTES_TO_OPEN = 2  # 每次搜索只打开点赞靠前的 2 篇取全文,控制请求量


class XiaohongshuProvider(PlatformProvider):
    name = "xhs"
    display_name = "小红书"
    requires_login = True

    def __init__(self, settings: Settings, limiter: RateLimiter, store: CookieStore):
        self.settings = settings
        self.limiter = limiter
        self.store = store

    async def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        cookies = self.store.load(self.name)
        if not cookies:
            raise NotLoggedInError(
                "小红书未登录:请先运行 python -m app.platforms.login xhs 扫码登录"
            )
        try:
            return await self._search(query, max_results, cookies)
        except NotLoggedInError:
            raise
        except Exception as e:
            raise PlatformError(redact(f"小红书搜索失败: {e}")) from e

    async def _search(
        self, query: str, max_results: int, cookies: list[dict]
    ) -> list[SearchResult]:
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True, args=["--disable-blink-features=AutomationControlled"]
            )
            try:
                ctx = await browser.new_context(
                    user_agent=BROWSER_UA,
                    viewport={"width": 1280, "height": 800},
                    locale="zh-CN",
                )
                # 抹掉自动化标志,降低被风控识别(进而作废用户会话)的概率
                await ctx.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', "
                    "{get: () => undefined})"
                )
                await ctx.add_cookies(
                    [
                        c
                        for c in cookies
                        if "xiaohongshu.com" in c.get("domain", "")
                    ]
                )
                page = await ctx.new_page()

                await self.limiter.acquire(self.name)
                await page.goto(
                    _SEARCH_URL.format(kw=quote(query)),
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
                await page.wait_for_timeout(3000)
                # 快速识别登录墙,避免对已失效会话反复空等/撞击
                body = await page.evaluate("document.body.innerText") or ""
                if "login" in page.url or "登录后查看" in body:
                    raise NotLoggedInError(
                        "小红书登录态已失效(可能触发平台风控),请重新运行 "
                        "python -m app.platforms.login xhs"
                    )
                await page.wait_for_selector("section.note-item", timeout=15000)
                cards = await page.eval_on_selector_all(
                    "section.note-item", _EXTRACT_JS % max_results
                )

                results = []
                for c in cards:
                    href = c.get("href") or ""
                    if not href:
                        continue
                    if href.startswith("/"):
                        href = "https://www.xiaohongshu.com" + href
                    results.append(
                        SearchResult(
                            title=c.get("title") or "小红书笔记",
                            url=href,
                            snippet=(
                                f"作者:{c.get('author') or '未知'} "
                                f"点赞:{c.get('likes') or '0'}"
                            ),
                        )
                    )

                # 只打开前 N 篇取全文,控制请求量与耗时
                for r in results[:_NOTES_TO_OPEN]:
                    await self.limiter.acquire(self.name)
                    try:
                        await page.goto(
                            r.url, wait_until="domcontentloaded", timeout=20000
                        )
                        await page.wait_for_selector(
                            "#detail-desc, .note-content", timeout=8000
                        )
                        desc = await page.eval_on_selector(
                            "#detail-desc, .note-content", "el => el.textContent"
                        )
                        r.content = (desc or "").strip()[
                            : self.settings.max_content_chars
                        ]
                    except Exception:
                        pass  # 单篇正文失败不影响其他结果
                return results
            finally:
                await browser.close()
