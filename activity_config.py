"""扫码活动配置校验与加密保存。Created by 朱圳。"""
import re
from datetime import datetime

from activity_catalog import ACTIVITIES, default_activities
from activity_http import ActivityError, has_web_grant, parse_cookie, require_cookie_identity
from desktop_storage import read_json, write_json


def default_config(cookie="", authorized_at=""):
    return {"version": 2, "enabled": default_activities() if cookie else ["chronicle"],
            "web_cookie": cookie, "web_authorized_at": authorized_at, "daoju_cookie": "",
            "wegame_copy_date": "", "lottery": False}


def validate_config(config):
    if not isinstance(config, dict):
        raise ValueError("活动配置必须为 JSON 对象")
    if set(config) - set(default_config()):
        raise ValueError("活动配置包含不支持的配置项")
    if config.get("version", 2) != 2:
        raise ValueError("活动配置版本不匹配")
    result = {**default_config(config.get("web_cookie", "")), **config}
    enabled = result["enabled"]
    if (not isinstance(enabled, list)
            or any(not isinstance(key, str)
                   or (key not in ACTIVITIES and not re.fullmatch(r"custom_[a-z0-9]{6,20}", key))
                   for key in enabled)
            or len(set(enabled)) != len(enabled)):
        raise ValueError("活动列表包含未知或重复项目")
    if not isinstance(result["lottery"], bool):
        raise ValueError("抽奖选项必须为 true 或 false")
    parse_cookie(result["web_cookie"])
    parse_cookie(result["daoju_cookie"])
    if not isinstance(result["wegame_copy_date"], str):
        raise ValueError("分享日期格式无效")
    if result["wegame_copy_date"]:
        datetime.strptime(result["wegame_copy_date"], "%Y-%m-%d")
    if not isinstance(result["web_authorized_at"], str):
        raise ValueError("授权时间格式无效")
    if result["web_authorized_at"]:
        datetime.strptime(result["web_authorized_at"], "%Y-%m-%d %H:%M:%S")
    return result


def load_config(directory):
    path = directory / "activity_settings.json"
    if not path.exists():
        return default_config()
    data = read_json(path)
    if isinstance(data, dict) and "version" not in data:
        # 旧勾选和抽奖选项不跨期沿用。
        data = default_config(data.get("web_cookie", ""), data.get("web_authorized_at", ""))
    return validate_config(data)


def save_config(directory, config):
    write_json(directory / "activity_settings.json", validate_config(config), secret=True)


def save_daoju_authorization(directory, cookie):
    """道聚城单独授权不覆盖主活动的 QQ 互联授权和勾选项。"""
    account = read_json(directory / "session.json")
    values = require_cookie_identity(cookie, account["uin"])
    if not values.get("uin") or not values.get("skey"):
        raise ActivityError("请使用同一 QQ 完成道聚城授权")
    save_config(directory, {**load_config(directory), "daoju_cookie": cookie})


def save_account_authorization(directory, cookie):
    """只允许给当前目录中的同一 QQ 保存官网授权。"""
    account = read_json(directory / "session.json")
    values = require_cookie_identity(cookie, account["uin"])
    if not has_web_grant(values):
        raise ActivityError("官网未授予网页访问权限")
    config = load_config(directory)
    if not config["web_cookie"]:
        config["enabled"] = default_activities()
    save_config(directory, {**config, "web_cookie": cookie,
                            "web_authorized_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})


def save_web_authorization(directory, cookie):
    """按实际 QQ 更新已添加账户，只修改该账户的网页登录授权。"""
    values = parse_cookie(cookie)
    actual_qq = values.get("uin", "").lstrip("o0")
    if not re.fullmatch(r"\d{5,20}", actual_qq) or not has_web_grant(values):
        raise ActivityError("网页登录身份不完整，请重新扫码")
    require_cookie_identity(cookie, actual_qq)
    accounts = read_json(directory.parent.parent / "accounts.json")
    for account in accounts:
        identifier = account.get("id", "")
        if not re.fullmatch(r"[a-f0-9]{32}", identifier):
            continue
        target = directory.parent / identifier
        try:
            session = read_json(target / "session.json")
        except (OSError, ValueError):
            continue
        if str(session.get("uin", "")).lstrip("o0") != actual_qq:
            continue
        save_account_authorization(target, cookie)
        return target, account["name"]
    raise ActivityError("未找到该 QQ 对应的账户，请先扫码添加账户")
