"""活动网络边界：固定域名、超时、串行限速、统一响应检查。"""
import json
import re
import time
from http.cookies import SimpleCookie
from urllib.parse import urlparse

import requests

from activity_catalog import beijing_stamp

ALLOWED_HOSTS = {"comm.aci.game.qq.com", "comm.ams.game.qq.com", "x6m5.ams.game.qq.com", "dzhu.qq.com",
                 "agw.xinyue.qq.com"}
RATE_LIMIT_CODES = {"429", "190001", "99999", "-9999"}


def is_allowed_activity_host(hostname):
    """只允许向腾讯官方 HTTPS 域名发送活动凭证。"""
    host = (hostname or "").lower().rstrip(".")
    return host in ALLOWED_HOSTS or host == "qq.com" or host.endswith(".qq.com")


class ActivityError(Exception):
    """可以直接向用户展示的业务错误。"""
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = str(code) if code is not None else None


class AssistantAuthError(ActivityError):
    """助手登录已失效，需要重新扫码。"""


class WebAuthError(ActivityError):
    """官网凭证已被服务器拒绝。"""


def parse_json(text):
    text = text.strip()
    try:
        value = json.loads(text)
    except ValueError:
        match = re.fullmatch(r"[\w.$]+\s*\((.*)\)\s*;?", text, re.S)
        if not match:
            raise ActivityError("接口未返回 JSON，请检查登录态或活动版本")
        value = json.loads(match.group(1))
    if not isinstance(value, dict):
        raise ActivityError("接口响应格式已变化")
    return value


def parse_cookie(value):
    if not isinstance(value, str) or len(value) > 32768 or any(ch in value for ch in "\r\n"):
        raise ValueError("Cookie 格式无效")
    cookie = SimpleCookie()
    try:
        cookie.load(value)
    except Exception as error:
        raise ValueError("Cookie 格式无效") from error
    return {key: item.value for key, item in cookie.items()}


def require_cookie_identity(cookie, expected_qq):
    values = parse_cookie(cookie)
    candidates = [values[key].lstrip("o0") for key in ("uin", "p_uin", "ptui_loginuin") if values.get(key)]
    if not candidates or any(value != str(expected_qq).lstrip("o0") for value in candidates):
        raise ActivityError("Cookie 的 QQ 与该账户不一致或缺少 uin，请重新配置")
    return values


def has_web_grant(values):
    """网页授权可以是官网 uin/skey，也可以是 QQ 互联 openid/access_token。"""
    if values.get("skey"):
        return True
    return (values.get("acctype") == "qc" and bool(values.get("openid"))
            and bool(values.get("access_token")))


def web_cookie_header(cookie, values=None):
    """QQ 互联 Cookie 只把互联字段发给活动接口，uin 仅用于本地身份校验。"""
    values = values if values is not None else parse_cookie(cookie)
    if not has_web_grant(values) or not values.get("access_token"):
        return cookie
    fields = (("acctype", "qc"), ("openid", values.get("openid", "")),
              ("access_token", values["access_token"]), ("appid", values.get("appid", "")))
    return "; ".join(f"{key}={value}" for key, value in fields if value)


def ensure_success(response):
    for field in ("ret", "iRet", "returnCode", "code", "result"):
        if field in response and isinstance(response[field], (int, str)):
            if str(response[field]) not in ("0", "200"):
                message = response.get("msg") or response.get("sMsg") or response.get("returnMsg") or "未满足领取条件"
                raise ActivityError(f"接口返回 {response[field]}：{str(message)[:180]}", response[field])
    for field in ("flowRet", "modRet"):
        if isinstance(response.get(field), dict):
            ensure_success(response[field])
    return response


class ActivityHttp:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36"
        self.last_request = 0
        self.deadline = ""

    def request(self, method, url, *, min_interval=2, **options):
        parsed = urlparse(url)
        if parsed.scheme != "https" or not is_allowed_activity_host(parsed.hostname):
            raise ActivityError("拒绝向非活动域名发送凭证")
        delay = min_interval - (time.monotonic() - self.last_request)
        if delay > 0:
            time.sleep(delay)
        if self.deadline and beijing_stamp() > self.deadline:
            raise ActivityError("活动已截止，未发送请求")
        self.last_request = time.monotonic()
        response = self.session.request(method, url, timeout=25, allow_redirects=False, **options)
        if response.status_code in (301, 302, 303, 307, 308):
            return response
        if response.status_code != 200:
            raise ActivityError(f"HTTP {response.status_code}，请检查网络或稍后执行",
                                429 if response.status_code == 429 else None)
        if len(response.content) > 4 * 1024 * 1024:
            raise ActivityError("接口响应过大")
        return response

    def json(self, method, url, **options):
        response = self.request(method, url, **options)
        if response.is_redirect:
            raise ActivityError("接口跳转至登录页，请更新授权")
        return ensure_success(parse_json(response.text))


def run_step(summary, label, callback, quiet_success=False, *, success="完成"):
    try:
        pending_before = len(summary["pending"])
        result = callback()
        status = "待处理" if len(summary["pending"]) > pending_before else success
        summary["actions"].append({"action": label, "result": status})
        if not quiet_success:
            print(f"[{label}] {status}", flush=True)
        return result
    except (ActivityError, requests.RequestException, OSError, ValueError, KeyError, TypeError, IndexError, SystemExit) as error:
        if isinstance(error, (requests.RequestException, TimeoutError, ConnectionError)):
            summary["network_failure"] = True
        if isinstance(error, ActivityError) and error.code in RATE_LIMIT_CODES:
            summary["rate_limited"] = True
        if isinstance(error, AssistantAuthError):
            summary["auth_expired"] = True
        if isinstance(error, WebAuthError):
            summary["web_auth_expired"] = True
        message = str(error) if isinstance(error, ActivityError) else f"{type(error).__name__}，请检查配置、网络或接口版本"
        summary["pending"].append(f"{label}：{message}")
        print(f"[{label}] {message}", flush=True)
        return None
