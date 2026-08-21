"""平台扫码登录 CLI:用户在弹出的真实浏览器中自行登录,程序只保存 cookie。

安全说明:
- 程序不接触密码、短信验证码;登录动作完全由用户本人在平台官方页面完成;
- cookie 只保存到本地 SECRETS_DIR(0600 权限,可选 Fernet 加密),绝不上传;
- 强烈建议使用专用小号登录爬取,避免影响个人主号。

行为约定:
- 浏览器窗口打开后不自动关闭、不设扫码超时,完全由用户手动关闭;
- 检测到登录成功即自动保存 cookie,用户随后关闭窗口,程序随之退出。

用法:
    python -m app.platforms.login xhs            打开浏览器扫码登录,存 cookie 后手动关窗结束
    python -m app.platforms.login xhs --check    检查本地 cookie 状态
    python -m app.platforms.login --check        不传平台名时检查全部平台
    python -m app.platforms.login xhs --logout   删除本地 cookie(退出登录)
"""
import argparse
import sys
import time

from app.config import get_settings

from .cookies import CookieStore

# 平台 → (登录页地址, 登录成功后应出现的标志性 cookie 名)
_PLATFORMS = {
    "xhs": ("https://www.xiaohongshu.com", "web_session"),
    "zhihu": ("https://www.zhihu.com", "z_c0"),
}


def _store() -> CookieStore:
    s = get_settings()
    return CookieStore(s.secrets_dir, s.cookie_encryption_key)


def cmd_login(platform: str) -> int:
    from playwright.sync_api import sync_playwright

    url, marker = _PLATFORMS[platform]
    store = _store()
    print("即将打开浏览器,请在页面中自行扫码/登录(程序不接触密码与验证码)。")
    print("窗口不会自动关闭:登录成功后 cookie 自动保存,由你手动关闭窗口结束。")
    saved = False
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        try:
            ctx = browser.new_context()
            page = ctx.new_page()
            try:
                page.goto(url, timeout=60000, wait_until="domcontentloaded")
            except Exception:
                print("页面打开异常,可在浏览器里手动刷新后继续。")
            # 轮询登录态;不主动关窗,用户关窗(页面清空/连接断开)即结束
            while browser.is_connected():
                if not ctx.pages:
                    break  # 用户已手动关闭窗口
                try:
                    cookies = ctx.cookies()
                except Exception:
                    break  # 浏览器连接已断开
                if not saved and any(c["name"] == marker for c in cookies):
                    store.save(platform, cookies)
                    saved = True
                    print(
                        f"已检测到登录,{platform} 的 cookie 已保存到 {store.dir}。"
                        "现在可以直接关闭浏览器窗口。"
                    )
                time.sleep(2)
        finally:
            # 仅在异常路径下兜底关窗;正常流程中窗口已由用户手动关闭
            if browser.is_connected():
                try:
                    browser.close()
                except Exception:
                    pass
    if saved:
        return 0
    print("未检测到成功登录,未保存 cookie。", file=sys.stderr)
    return 1


def _check(store: CookieStore, platform: str) -> bool:
    cookies = store.load(platform)
    if cookies:
        print(f"{platform}: 已保存 {len(cookies)} 条 cookie")
        return True
    print(f"{platform}: 未登录")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(
        description="平台扫码登录(只保存 cookie 到本机)"
    )
    parser.add_argument("platform", nargs="?", choices=sorted(_PLATFORMS))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="检查本地 cookie 状态")
    group.add_argument("--logout", action="store_true", help="删除本地 cookie")
    args = parser.parse_args()

    store = _store()
    if args.check:
        if args.platform:
            return 0 if _check(store, args.platform) else 1
        # 不传平台名时检查全部平台
        results = [_check(store, name) for name in sorted(_PLATFORMS)]
        return 0 if all(results) else 1
    if not args.platform:
        parser.error("登录/登出必须指定平台名")
    if args.logout:
        if store.delete(args.platform):
            print(f"{args.platform}: cookie 已删除")
        else:
            print(f"{args.platform}: 本就没有 cookie")
        return 0
    return cmd_login(args.platform)


if __name__ == "__main__":
    sys.exit(main())
