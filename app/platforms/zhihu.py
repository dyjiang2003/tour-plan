"""知乎:搜索接口要求登录(ZERR_NOT_LOGIN)。

方案:Playwright 加载用户 cookie 打开搜索页,拦截页面自己发出的
search_v3 API 响应(签名由知乎前端 JS 完成,我们不伪造)。
cookie 经 python -m app.platforms.login zhihu 扫码获得;只读操作。
"""
import re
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

_SEARCH_URL = "https://www.zhihu.com/search?type=content&q={kw}"
_TAG_RE = re.compile(r"<[^>]+>")
# _spm_id、utm_* 等跟踪参数名
_TRACKING_PARAM_RE = re.compile(r"^(_spm_id|spm|utm_)")


def _clean_url(url: str) -> str:
    """去掉 URL 上的 _spm_id、utm_* 等跟踪参数。"""
    if "?" not in url:
        return url
    base, query = url.split("?", 1)
    kept = [
        p for p in query.split("&")
        if p and not _TRACKING_PARAM_RE.match(p.split("=", 1)[0])
    ]
    return f"{base}?{'&'.join(kept)}" if kept else base


class ZhihuProvider(PlatformProvider):
    name = "zhihu"
    display_name = "知乎"
    requires_login = True

    def __init__(self, settings: Settings, limiter: RateLimiter, store: CookieStore):
        self.settings = settings
        self.limiter = limiter
        self.store = store

    async def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        cookies = self.store.load(self.name)
        if not cookies:
            raise NotLoggedInError(
                "知乎搜索需要登录:请运行 python -m app.platforms.login zhihu"
            )
        try:
            return await self._search(query, max_results, cookies)
        except NotLoggedInError:
            raise
        except Exception as e:
            raise PlatformError(redact(f"知乎搜索失败: {e}")) from e

    async def _search(
        self, query: str, max_results: int, cookies: list[dict]
    ) -> list[SearchResult]:
        from playwright.async_api import async_playwright

        captured: list[dict] = []

        async def on_response(resp):
            if "search_v3" not in resp.url:
                return
            try:
                if resp.status == 200:
                    captured.append(await resp.json())
                elif resp.status in (401, 403):
                    captured.append({"__unauthorized__": True})
            except Exception:
                pass

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                ctx = await browser.new_context(user_agent=BROWSER_UA)
                await ctx.add_cookies(
                    [c for c in cookies if "zhihu.com" in c.get("domain", "")]
                )
                page = await ctx.new_page()
                page.on("response", on_response)
                await self.limiter.acquire(self.name)
                await page.goto(
                    _SEARCH_URL.format(kw=quote(query)),
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
                # 等搜索 API 响应,最多 15 秒
                for _ in range(30):
                    if captured:
                        break
                    await page.wait_for_timeout(500)
            finally:
                await browser.close()

        if not captured:
            raise PlatformError("知乎搜索无 API 响应(可能触发反爬)")
        if captured[0].get("__unauthorized__"):
            raise NotLoggedInError(
                "知乎 cookie 已失效,请重新运行 python -m app.platforms.login zhihu"
            )

        results = []
        for item in captured[0].get("data", []):
            r = self._to_result(item.get("type", ""), item.get("object") or {})
            if r:
                results.append(r)
            if len(results) >= max_results:
                break
        if not results:
            raise PlatformError("知乎搜索无结果")
        return results

    def _to_result(self, item_type: str, obj: dict) -> SearchResult | None:
        if item_type == "search_result":
            # 新版搜索返回统一卡片,真实类型在 object.type,url 是 API 地址需换成网页地址
            inner, oid = obj.get("type", ""), obj.get("id")
            body = obj.get("content") or obj.get("excerpt") or ""
            text = " ".join(_TAG_RE.sub("", body).split())
            title = " ".join(_TAG_RE.sub("", obj.get("excerpt", "")).split())[:40]
            if inner == "answer" and oid:
                url = f"https://www.zhihu.com/answer/{oid}"
            elif inner == "article" and oid:
                url = f"https://zhuanlan.zhihu.com/p/{oid}"
            else:
                return None
            if not title or not text:
                return None
            vote = obj.get("voteup_count")
            snippet = (f"赞同{vote} " if vote is not None else "") + text[:500]
            return SearchResult(
                title=title,
                url=_clean_url(url),
                snippet=snippet,
                content=text[: self.settings.max_content_chars],
            )
        if item_type == "answer":
            q = obj.get("question") or {}
            title = q.get("name") or ""
            qid, aid = q.get("id"), obj.get("id")
            url = (
                f"https://www.zhihu.com/question/{qid}/answer/{aid}"
                if qid and aid
                else ""
            )
            body = obj.get("content") or obj.get("excerpt") or ""
        elif item_type == "article":
            title = obj.get("title") or ""
            url = (
                f"https://zhuanlan.zhihu.com/p/{obj['id']}" if obj.get("id") else ""
            )
            body = obj.get("content") or obj.get("excerpt") or ""
        else:
            return None
        if not title or not url:
            return None
        text = " ".join(_TAG_RE.sub("", body).split())
        # 正文直接用 API 全文(截断):知乎页面对外抓取一律 403,通用抓取拿不到
        return SearchResult(
            title=title.strip(),
            url=_clean_url(url),
            snippet=text[:500],
            content=text[: self.settings.max_content_chars],
        )
