"""graph→QQ 互联授权：从助手扫码会话静默换取官网 openid / access_token。

移植自 TimeEternal/dnf-helper 的 ``hydrateWebSessionFromGraphCookie``：
graph.qq.com 的 p_skey（缺失时用 pt4_auth 静默签发）→ g_tk →
graph oauth2.0/authorize 换 code → ams.userLoginSvr/qcCodeToOpenId
换 openid + access_token。

本模块只产出候选 QQ 互联 Cookie（带上当前账户的 uin 便于身份校验），
是否属于该账户、是否有效仍由 activity_login.check_website 只读验证后
才会保存。任何一步失败都返回空串，调用方回退到其他授权方式。
"""
import json
import re
import time
import uuid
from urllib.parse import parse_qs, urljoin, urlparse, urlunparse

import requests

from activity_http import ActivityError
from dual_login import PT4_ENDPOINTS, login_ticket
from qq_login import hash33

QQ_CONNECT_APPID = "101491592"
GRAPH_APPID = "716027609"
GRAPH_DAID = "383"
REDIRECT_URI = "https://milo.qq.com/comm-htdocs/login/qc_redirect.html"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36")

# 与 activity_web_login.secure_login_url 一致，额外允许 graph.qq.com。
JUMP_HOSTS = {"graph.qq.com", "xui.ptlogin2.qq.com", "ssl.ptlogin2.qq.com",
              "ptlogin2.qq.com", "ptlogin2.game.qq.com", "ptlogin4.game.qq.com",
              "ssl.ptlogin4.game.qq.com", "dnf.qq.com"}
MAX_JUMPS = 6


def compute_gtk(secret):
    """腾讯 g_tk（Times33，种子 5381），与上游 gtk_utils.computeGtk 一致。"""
    value = 5381
    for char in secret:
        value = (value + (value << 5) + ord(char)) & 0xFFFFFFFF
    return value & 0x7FFFFFFF


def trusted_graph_url(url):
    """登录跳转先校验域名再强制 HTTPS，绝不访问白名单以外的地址。"""
    parsed = urlparse(url)
    try:
        valid_port = parsed.port in (None, 80 if parsed.scheme == "http" else 443)
    except ValueError:
        valid_port = False
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in JUMP_HOSTS
            or not valid_port or parsed.username or parsed.password):
        raise ActivityError(f"官网授权跳转地址不受支持（{parsed.hostname or '无域名'}）")
    return urlunparse(parsed._replace(scheme="https", netloc=parsed.hostname))


def cookie_for(session, name, domain):
    """读取指定域下未过期的 Cookie，同一名字跨域可能有两个值。"""
    for entry in session.cookies:
        if (entry.name == name and domain in (entry.domain or "")
                and entry.value and not entry.is_expired()):
            return entry.value
    return ""


def follow_graph_jump(session, url, cancelled=None):
    """只在固定登录域名内跟随跳转，让 graph.qq.com 的 Cookie 落地。"""
    for _ in range(MAX_JUMPS):
        if cancelled is not None and cancelled.is_set():
            return
        url = trusted_graph_url(url)
        response = session.get(url, timeout=20, allow_redirects=False,
                               headers={"Referer": "https://xui.ptlogin2.qq.com/"})
        if not response.is_redirect:
            return
        url = urljoin(url, response.headers.get("Location", ""))


def graph_pskey(session, cancelled=None):
    """取得 graph.qq.com 的 p_skey，缺失时复用本次扫码的票据静默签发。"""
    pskey = cookie_for(session, "p_skey", "graph.qq.com")
    if pskey:
        return pskey
    ticket = login_ticket(session)
    if not ticket:
        return ""
    params = {"daid": GRAPH_DAID, "appid": GRAPH_APPID,
              "auth_token": str(hash33(ticket)), "s_url": "https://graph.qq.com/"}
    for endpoint in PT4_ENDPOINTS:
        if cancelled is not None and cancelled.is_set():
            return ""
        try:
            response = session.get(endpoint, params=params, allow_redirects=False, timeout=20,
                                   headers={"Referer": "https://xui.ptlogin2.qq.com/"})
        except requests.RequestException:
            continue
        match = re.search(r"ptui_auth_CB\('0','(https?://[^']+)'", response.text)
        if match:
            try:
                follow_graph_jump(session, match.group(1), cancelled)
            except (ActivityError, requests.RequestException):
                continue
            return cookie_for(session, "p_skey", "graph.qq.com")
    return ""


def authorize_code(session, pskey, cancelled=None):
    """用 graph p_skey 静默授权官网 QQ 互联应用，从跳转地址取 code。"""
    if cancelled is not None and cancelled.is_set():
        return ""
    form = {"response_type": "code", "client_id": QQ_CONNECT_APPID,
            "redirect_uri": REDIRECT_URI, "scope": "get_user_info", "state": "STATE",
            "switch": "", "from_ptlogin": "1", "src": "1", "update_auth": "1",
            "openapi": "80901010", "g_tk": str(compute_gtk(pskey)),
            "auth_time": str(int(time.time() * 1000)), "ui": uuid.uuid4().hex.upper()}
    response = session.post("https://graph.qq.com/oauth2.0/authorize", data=form,
                            allow_redirects=False, timeout=20,
                            headers={"Content-Type": "application/x-www-form-urlencoded",
                                     "Referer": ("https://graph.qq.com/oauth2.0/show?"
                                                 f"which=Login&display=pc&client_id={QQ_CONNECT_APPID}"),
                                     "Origin": "https://graph.qq.com", "User-Agent": UA})
    location = response.headers.get("Location", "")
    return parse_qs(urlparse(location).query).get("code", [""])[0]


def parse_credential_json(text):
    """解析 JSONP（含 try{...}catch 包裹），只取大括号匹配的 JSON 对象。"""
    if not isinstance(text, str) or len(text) > 262144:
        return {}
    for match in re.finditer(r"\{", text):
        start = match.start()
        depth = 0
        quoted = escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if quoted:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    quoted = False
                continue
            if char == '"':
                quoted = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        data = json.loads(text[start:index + 1])
                    except ValueError:
                        break
                    if isinstance(data, dict):
                        return data
                    break
    return {}


def code_to_openid(session, code, cancelled=None):
    """用授权 code 换取官网 openid / access_token，校验接口返回码。"""
    if not code or (cancelled is not None and cancelled.is_set()):
        return {}
    params = {"a": "qcCodeToOpenId", "qc_code": code, "appid": QQ_CONNECT_APPID,
              "redirect_uri": REDIRECT_URI, "callback": "cb"}
    response = session.get("https://ams.game.qq.com/ams/userLoginSvr", params=params,
                           timeout=20, allow_redirects=False,
                           headers={"Referer": "https://dnf.qq.com/", "User-Agent": UA})
    data = parse_credential_json(response.text)
    if str(data.get("iRet")) != "0":
        return {}
    openid = str(data.get("openid") or "")
    access_token = str(data.get("access_token") or "")
    if not openid or not access_token:
        return {}
    return {"openid": openid, "access_token": access_token, "appid": QQ_CONNECT_APPID}


def qq_connect_cookie(session, uin, cancelled=None):
    """返回候选 QQ 互联 Cookie；任何一步失败都返回空串。"""
    pskey = graph_pskey(session, cancelled)
    if not pskey:
        return ""
    code = authorize_code(session, pskey, cancelled)
    if not code:
        return ""
    credentials = code_to_openid(session, code, cancelled)
    if not credentials:
        return ""
    numeric_uin = re.sub(r"\D", "", str(uin)).lstrip("0")
    if not numeric_uin:
        return ""
    return "; ".join((f"uin=o0{numeric_uin}", "acctype=qc",
                      f"openid={credentials['openid']}",
                      f"access_token={credentials['access_token']}",
                      f"appid={QQ_CONNECT_APPID}"))
