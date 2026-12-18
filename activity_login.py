"""QQ 登录后的官网只读验证与账户状态。"""
from hashlib import sha256
import re

from requests import RequestException

from activity_catalog import ACTIVITIES
from activity_config import load_config, save_account_authorization
from activity_http import (ActivityError, ActivityHttp, WebAuthError, has_web_grant,
                           require_cookie_identity)
from activity_ide import IdeActivity
from desktop_storage import read_json, write_json


def website_status(config, result):
    cookie = config["web_cookie"]
    if not cookie:
        return "未授权"
    if result.get("web_auth_fingerprint") == sha256(cookie.encode()).hexdigest():
        if result.get("web_auth_expired"):
            return "已失效"
        if result.get("web_verified"):
            return "已验证"
    return "待验证"


def verify_website(account, cookie):
    """只读查询长期活动的绑定状态，不要求已经绑定角色，不触发领奖。"""
    if not has_web_grant(require_cookie_identity(cookie, account["uin"])):
        raise ActivityError("缺少网页授权")
    http = ActivityHttp()
    try:
        activity = IdeActivity(http, "phone", ACTIVITIES["phone"][2], account, {"web_cookie": cookie})
        activity.query_binding()
    finally:
        http.session.close()


def record_verification(directory, cookie, valid):
    path = directory / "result.json"
    try:
        result = read_json(path)
    except FileNotFoundError:
        result = {}
    if not isinstance(result, dict):
        raise ValueError("账户结果格式错误")
    result.update(web_auth_fingerprint=sha256(cookie.encode()).hexdigest(),
                  web_verified=valid is True, web_auth_expired=valid is False)
    write_json(path, result, secret=True)


def existing_account(directory, uin):
    """添加已有 QQ 时，官网验证与账户列表使用同一个目录。"""
    index = directory.parent.parent / "accounts.json"
    if not index.exists():
        return directory
    accounts = read_json(index)
    if any(item["id"] == directory.name for item in accounts):
        return directory
    for item in accounts:
        identifier = item.get("id", "")
        if not re.fullmatch("[a-f0-9]{32}", identifier):
            continue
        target = directory.parent / identifier
        try:
            existing = read_json(target / "session.json")
        except (OSError, ValueError):
            continue
        if isinstance(existing, dict) and str(existing.get("uin", "")).lstrip("o0") == str(uin).lstrip("o0"):
            return target
    return directory


def check_website(directory, candidate=None, *, cancelled=None):
    """仅验证用户在官网确认的授权。网络故障不等同于授权失效。"""
    account = read_json(directory / "session.json")
    saved = load_config(directory)["web_cookie"]
    cookie = candidate if candidate is not None else saved
    if not cookie:
        record_verification(directory, "", None)
        return "未授权"
    try:
        require_cookie_identity(cookie, account["uin"])
    except ActivityError:
        if candidate is not None:
            raise
        record_verification(directory, cookie, False)
        return "已失效"
    try:
        verify_website(account, cookie)
    except WebAuthError:
        if cookie == saved:
            record_verification(directory, cookie, False)
        return "已失效"
    except (ActivityError, RequestException, ValueError, KeyError, TypeError):
        if cookie == saved:
            record_verification(directory, cookie, None)
        return "待验证"
    if cancelled is not None and cancelled.is_set():
        return "待验证"
    if cookie != saved:
        save_account_authorization(directory, cookie)
    record_verification(directory, cookie, True)
    return "已验证"
