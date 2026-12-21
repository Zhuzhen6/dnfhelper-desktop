"""真实 WebView 一码双登：一次扫码同时登录助手和官网。

原理（对齐上游 Flutter 版的真实浏览器链路）：
  1. Playwright 启动系统 Chrome，加载带签名的 openmobile 授权页；页面自动
     跳到 ptlogin 扫码页，浏览器执行站内 JS 完成登录。
  2. 手机 QQ 扫码并确认后，页面跳到 imgcache 的 proxy.htm，access_token /
     openid 落在该 URL 的 fragment 里（不在 auth:// 回调、也不在 Cookie）。
  3. 用 access_token / openid 调助手 /user/login 换 userId / token，写 session.json。
  4. 同一份票据组装成活动引擎认可的 QQ 互联 Cookie（acctype=qc），经
     check_website 只读验证通过后保存为官网授权——无需第二次扫码。

设计约束：
  - 只在本机有 Playwright + 系统 Chrome 时可用；否则 scan() 抛 WebViewUnavailable，
    调用方自动回退到原来的两次扫码流程，不影响既有行为。
  - 浏览器只访问固定白名单域名；不读取、不复用用户日常浏览器会话（独立上下文）。
  - 扫码和信用确认共用本次独立窗口。凭据由 desktop_login 核对后保存。
"""
from contextlib import contextmanager
import hashlib
import re
import threading
import time
from urllib.parse import urlencode

PKG = "com.tencent.gamehelper.dnf"
CERT = "f8cdcfe8b8e226916e466b454cc72d24"
APP_ID = "1105742785"
# proxy.htm 允许出现的域名（回调票据页）。
TICKET_HOSTS = ("imgcache.qq.com", "openmobile.qq.com", "connect.qq.com")


class WebViewUnavailable(RuntimeError):
    """本机缺少 Playwright 或系统 Chrome，调用方应回退到两次扫码。"""


class WebViewCancelled(RuntimeError):
    """用户在扫码过程中取消。"""


def oauth_url():
    """构造带签名的 openmobile 授权页地址（与验证脚本一致）。"""
    ts = str(int(time.time()))
    sign = hashlib.md5(f"{PKG}_{CERT}_{ts}".encode()).hexdigest().lower()
    params = {"response_type": "token", "client_id": APP_ID,
              "redirect_uri": "auth://tauth.qq.com/", "scope": "all", "display": "mobile",
              "pf": "openmobile_android", "sdkp": "a", "sdkv": "3.5.14.lite",
              "status_os": "13", "status_machine": "23113RKC6C", "status_version": "33",
              "cancel_display": "1", "switch": "1", "compat_v": "1", "style": "qr",
              "show_download_ui": "false", "sign": sign, "time": ts}
    return "https://openmobile.qq.com/oauth2.0/m_authorize?" + urlencode(params)


def extract_ticket(url):
    """从回调 URL 里抓 access_token / openid。

    proxy.htm 的 fragment 里有两个 '#'，parse_qs 会错乱，这里用正则直接抓。
    返回 (access_token, openid)；任一缺失返回 (None, None)。
    """
    if not url:
        return None, None
    at = re.search(r"access_token=([^&#]+)", url)
    oid = re.search(r"openid=([^&#]+)", url)
    return (at.group(1) if at else None, oid.group(1) if oid else None)


def trusted_ticket_url(url):
    """票据页必须是指定的腾讯域名，避免把任意页面的文本当票据。"""
    from urllib.parse import urlparse
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return any(host == h or host.endswith("." + h) for h in TICKET_HOSTS)


def connect_cookie(uin, openid, access_token):
    """把一次扫码的票据组装成活动引擎认可的 QQ 互联 Cookie。

    uin 用于本地身份校验；外发时由 web_cookie_header 只保留互联字段。
    """
    numeric = re.sub(r"\D", "", str(uin or "")).lstrip("0")
    if not numeric or not openid or not access_token:
        return ""
    # appid 必须与 access_token/openid 的签发方一致。一次扫码拿到的是助手
    # 互联凭证（appid=1105742785），此处必须用它；qq_connect.route 的 token
    # 才是 101491592，两者不可混用，否则活动接口判 WebAuthError。
    return "; ".join((f"uin=o0{numeric}", "acctype=qc",
                      f"openid={openid}", f"access_token={access_token}",
                      f"appid={APP_ID}"))


def _window_state(page, state):
    """仅控制本次启动的 Chrome 窗口，不触碰用户日常浏览器。"""
    session = page.context.new_cdp_session(page)
    try:
        window = session.send("Browser.getWindowForTarget")
        session.send("Browser.setWindowBounds", {"windowId": window["windowId"],
                                                  "bounds": {"windowState": state}})
    finally:
        session.detach()


def show_credit_page(page):
    """无界面浏览器无需前置窗口；保留接口兼容旧调用。"""
    try:
        _window_state(page, "normal")
        page.bring_to_front()
    except Exception:
        pass


@contextmanager
def scan(on_qr, cancelled, *, timeout=180):
    """扫码完成后保留无界面浏览器，供同一上下文确认信用分授权。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise WebViewUnavailable("缺少 Playwright，回退两次扫码") from error

    with sync_playwright() as p:
        try:
            # 全程无界面：二维码由 on_qr 推到本程序登录窗口显示，
            # 不再弹出 Chrome 窗口让用户切过去扫码。
            browser = p.chromium.launch(channel="chrome", headless=True)
        except Exception as error:
            raise WebViewUnavailable(f"无法启动系统 Chrome：{error}") from error
        ctx = browser.new_context()
        credit_page = ctx.new_page()
        page = ctx.new_page()
        ticket = {}
        lock = threading.Lock()

        def watch(frame):
            """持续记录带有票据的回调页 URL（含 fragment）。"""
            url = frame.url or ""
            at, oid = extract_ticket(url)
            if at and oid and trusted_ticket_url(url):
                with lock:
                    ticket["url"] = url

        page.on("framenavigated", watch)
        try:
            page.goto(oauth_url(), timeout=30000, wait_until="domcontentloaded")
            page.wait_for_selector("img[src*=ptqrshow]", timeout=25000)
        except Exception as error:
            browser.close()
            raise WebViewUnavailable(f"授权页加载失败：{error}") from error

        gen_seen = ""
        last_qr = 0.0
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cancelled is not None and cancelled.is_set():
                browser.close()
                raise WebViewCancelled("用户取消扫码")
            with lock:
                found = ticket.get("url")
            if found:
                at, oid = extract_ticket(found)
                # 关闭助手回调页，确认窗口只显示信用服务自己的页面。
                page.close()
                try:
                    yield at, oid, credit_page
                finally:
                    if browser.is_connected():
                        browser.close()
                return

            # 刷新二维码：src 变化即代表换了一张，交给上层显示。
            # 轮询间隔和超时都压短，扫码确认后尽快跳出，不让拉二维码阻塞。
            now = time.time()
            if now - last_qr >= 0.8:
                last_qr = now
                try:
                    src = page.locator("img[src*=ptqrshow]").get_attribute("src", timeout=250)
                except Exception:
                    src = None
                if src and src != gen_seen:
                    gen_seen = src
                    full = src if src.startswith("http") else "https:" + src
                    try:
                        png = ctx.request.get(full, timeout=1500).body()
                        if png.startswith(b"\x89PNG") and on_qr:
                            on_qr(png)
                    except Exception:
                        pass
            page.wait_for_timeout(120)

        browser.close()
        raise WebViewUnavailable("扫码超时，回退两次扫码")
