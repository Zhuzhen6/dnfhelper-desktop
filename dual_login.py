"""一码双登：复用助手扫码得到的登录票据，免第二次扫码同步官网授权。

移植自 TimeEternal/dnf-helper（Flutter 版）的
``_pt4HydrateDomain`` / ``hydrateWebSessionFromGraphCookie``：助手扫码成功后，
ptlogin2 域会留下 ``supertoken``。用它算出 ``auth_token`` 请求 ``pt4_auth``，
即可为官网（dnf.qq.com）静默签发与二次扫码相同的 ``uin`` / ``skey``。

本模块只产生候选授权；是否属于当前账户、是否有效，由调用方交给
``activity_login.check_website`` 只读验证后才保存。任何一步失败都返回空串，
调用方回退到原有的官网二维码。
"""
import re
from urllib.parse import urljoin

import requests

from activity_http import ActivityError
from activity_web_login import secure_login_url, website_grant
from qq_login import hash33

# (daid, appid, s_url)：依次尝试本项目官网扫码使用的应用和上游使用的应用。
TARGETS = (("8", "21000127", "https://dnf.qq.com/"), ("8", "21000501", "https://dnf.qq.com/"))
PT4_ENDPOINTS = ("https://xui.ptlogin2.qq.com/ssl/pt4_auth", "https://ssl.ptlogin2.qq.com/pt4_auth")
MAX_JUMPS = 8


def login_ticket(session):
    """ptlogin2 域下的 supertoken，随 pt4_auth 请求自动带上对应的 superkey。"""
    for entry in session.cookies:
        if (entry.name == "supertoken" and entry.value and not entry.is_expired()
                and "ptlogin2.qq.com" in (entry.domain or "")):
            return entry.value
    return ""


def follow_login_jump(session, url, cancelled=None):
    """只在固定登录域名内跟随登录跳转，一旦取得官网授权立即停止。"""
    for _ in range(MAX_JUMPS):
        if cancelled is not None and cancelled.is_set():
            return ""
        try:
            url = secure_login_url(url)
        except ActivityError:
            return ""
        response = session.get(url, timeout=20, allow_redirects=False)
        cookie = website_grant(session)
        if cookie or not response.is_redirect:
            return cookie
        url = urljoin(url, response.headers.get("Location", ""))
    return ""


def pt4_hydrate(session, daid, appid, s_url, cancelled=None):
    """用本次扫码的 supertoken 为目标站点换取登录 Cookie，对应上游 _pt4HydrateDomain。"""
    ticket = login_ticket(session)
    if not ticket:
        return ""
    params = {"daid": daid, "appid": appid, "auth_token": str(hash33(ticket)), "s_url": s_url}
    for endpoint in PT4_ENDPOINTS:
        if cancelled is not None and cancelled.is_set():
            return ""
        response = session.get(endpoint, params=params, allow_redirects=False, timeout=20,
                               headers={"Referer": "https://xui.ptlogin2.qq.com/"})
        match = re.search(r"ptui_auth_CB\('0','(https?://[^']+)'", response.text)
        if match:
            return follow_login_jump(session, match.group(1), cancelled)
    return ""


def website_cookie_from_session(session, success_url="", cancelled=None):
    """返回候选官网授权 Cookie；无法同步时返回空串，由调用方回退到二次扫码。"""
    cookie = website_grant(session)
    if cookie:
        return cookie
    if success_url:
        cookie = follow_login_jump(session, success_url, cancelled)
        if cookie:
            return cookie
    for daid, appid, s_url in TARGETS:
        if cancelled is not None and cancelled.is_set():
            return ""
        try:
            cookie = pt4_hydrate(session, daid, appid, s_url, cancelled)
        except (requests.RequestException, OSError):
            continue
        if cookie:
            return cookie
    return ""
