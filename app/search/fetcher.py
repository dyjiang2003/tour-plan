"""抓取网页并抽取正文(trafilatura 去噪),控制长度以节省 token。"""
import asyncio
import random

import httpx
import trafilatura

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}

# 响应体超过 5MB 直接放弃,避免超大页面拖垮抓取
_MAX_BODY_BYTES = 5 * 1024 * 1024
# 失败后重试一次的指数退避区间(秒)
_RETRY_DELAY_RANGE = (1.0, 2.0)


def _extract(html: str) -> str:
    return trafilatura.extract(html) or ""


async def _get_with_retry(client: httpx.AsyncClient, url: str) -> httpx.Response:
    """GET 请求,失败时退避 1-2s 重试一次,仍失败则抛异常。"""
    for attempt in range(2):
        try:
            resp = await client.get(url)
            resp.raise_for_status()
            return resp
        except Exception:
            if attempt == 1:
                raise
            await asyncio.sleep(random.uniform(*_RETRY_DELAY_RANGE))
    raise RuntimeError("unreachable")


async def fetch_page_text(url: str, timeout: int = 15, max_chars: int = 3000) -> str:
    """返回网页正文纯文本,失败时抛异常由调用方兜底。"""
    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=True, headers=_HEADERS
    ) as client:
        resp = await _get_with_retry(client, url)
    # 按 content-type 跳过 PDF/压缩包等非 HTML 资源
    content_type = resp.headers.get("content-type", "").lower()
    if content_type and "html" not in content_type:
        raise ValueError(f"非 HTML 资源,已跳过: {content_type}")
    if len(resp.content) > _MAX_BODY_BYTES:
        raise ValueError(f"响应体过大({_MAX_BODY_BYTES // 1024 // 1024}MB 上限),已放弃")
    text = await asyncio.to_thread(_extract, resp.text)
    return text[:max_chars]
