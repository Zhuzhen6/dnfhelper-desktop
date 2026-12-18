"""QQ 登录后的官网只读验证与账户状态。"""
from hashlib import sha256

from requests import RequestException

from activity_catalog import ACTIVITIES
from activity_config import load_config, save_account_authorization
from activity_http import ActivityError, ActivityHttp, WebAuthError, require_cookie_identity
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
    if not require_cookie_identity(cookie, account["uin"]).get("skey"):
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
    except (OSError, ValueError):
        result = {}
    if not isinstance(result, dict):
        result = {}
    result.update(web_auth_fingerprint=sha256(cookie.encode()).hexdigest(),
                  web_verified=valid is True, web_auth_expired=valid is False)
    result.pop("auth_expired", None)
    write_json(path, result, secret=True)


def finish_website_login(directory, session):
    """仅处理本次双登申请中官网也认可的授权。失败不替换旧授权。"""
    from activity_web_login import website_grant
    account = read_json(directory / "session.json")
    saved = load_config(directory)["web_cookie"]
    # 上一次登录的成功标记不能替代本次验证。
    record_verification(directory, saved, None)
    candidate = website_grant(session) if session is not None else ""
    for cookie in dict.fromkeys((candidate, saved)):
        if not cookie:
            continue
        try:
            verify_website(account, cookie)
        except WebAuthError:
            if cookie == saved:
                record_verification(directory, cookie, False)
            continue
        except (ActivityError, RequestException, ValueError, KeyError, TypeError):
            continue
        if cookie != saved:
            save_account_authorization(directory, cookie)
        record_verification(directory, cookie, True)
        return True
    return False


def merge_website_login(source, target):
    """重复添加同一 QQ 时，保留原目录的活动勾选及历史。"""
    config = load_config(source)
    if config["web_cookie"] and website_status(config, read_json(source / "result.json")) == "已验证":
        save_account_authorization(target, config["web_cookie"])
        record_verification(target, config["web_cookie"], True)
    else:
        record_verification(target, load_config(target)["web_cookie"], None)
