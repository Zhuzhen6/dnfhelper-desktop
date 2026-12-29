"""全局活动选择与各账户独立的授权、搭档偏好。"""
import re
from datetime import datetime

from activity_catalog import ACTIVITIES, default_activities
from activity_http import ActivityError, has_web_grant, parse_cookie, require_cookie_identity
from desktop_storage import read_json, write_json

SHARED_FILE = "shared_activities.json"
JIANBAO_SWITCHES = ("jianbao_draw", "jianbao_share", "jianbao_like")
SWITCHES = ("lottery", "chronicle_auto_pair", "xinyue_auto_team", *JIANBAO_SWITCHES)
SHARED_FIELDS = ("enabled", "known", *SWITCHES)


def default_config(cookie="", authorized_at=""):
    # 无官网授权时也可参加使用助手登录的活动。
    active = default_activities()
    enabled = active.copy() if cookie else [key for key in active if key in ("chronicle", "jianbao26")]
    return {"version": 2, "enabled": enabled, "known": active if cookie else [],
            "web_cookie": cookie, "web_authorized_at": authorized_at, "daoju_cookie": "",
            "xinyue_invitation": "", "xinyue_partner": "", **dict.fromkeys(SWITCHES, True)}


def validate_config(config):
    if not isinstance(config, dict):
        raise ValueError("活动配置必须为 JSON 对象")
    defaults = default_config(config.get("web_cookie", ""))
    if set(config) - set(defaults):
        raise ValueError("活动配置包含不支持的配置项")
    if config.get("version", 2) != 2:
        raise ValueError("活动配置版本不匹配")
    result = {**defaults, **config}
    for keys in (result["enabled"], result["known"]):
        if (not isinstance(keys, list)
                or any(not isinstance(key, str)
                       or (key not in ACTIVITIES and not re.fullmatch(r"custom_[a-z0-9]{6,20}", key))
                       for key in keys)
                or len(set(keys)) != len(keys)):
            raise ValueError("活动列表包含未知或重复项目")
    if not isinstance(result["lottery"], bool):
        raise ValueError("抽奖选项必须为 true 或 false")
    if not isinstance(result["xinyue_auto_team"], bool):
        raise ValueError("心悦自动组队设置无效")
    if not isinstance(result["chronicle_auto_pair"], bool):
        raise ValueError("编年史自动配对设置无效")
    if not isinstance(result["jianbao_draw"], bool):
        raise ValueError("鉴宝快速抽奖设置无效")
    if not isinstance(result["jianbao_share"], bool):
        raise ValueError("鉴宝分享面板设置无效")
    if not isinstance(result["jianbao_like"], bool):
        raise ValueError("鉴宝自动点赞设置无效")
    partner = result["xinyue_partner"]
    if not isinstance(partner, str) or (partner and not re.fullmatch("[a-f0-9]{32}", partner)):
        raise ValueError("固定搭档账户无效")
    if partner and result["xinyue_invitation"]:
        raise ValueError("固定搭档与邀请码只能选一种")
    if result["xinyue_invitation"] != "":
        from activity_xinyue import team_code_valid
        if not team_code_valid(result["xinyue_invitation"]):
            raise ValueError("请填写以 DNF 开头的心悦队伍邀请码，或留空使用本机账号")
    parse_cookie(result["web_cookie"])
    parse_cookie(result["daoju_cookie"])
    if not isinstance(result["web_authorized_at"], str):
        raise ValueError("授权时间格式无效")
    if result["web_authorized_at"]:
        datetime.strptime(result["web_authorized_at"], "%Y-%m-%d %H:%M:%S")
    return result


def _load_account(directory):
    path = directory / "activity_settings.json"
    if not path.exists():
        return default_config()
    data = read_json(path)
    if isinstance(data, dict) and "version" not in data:
        # 旧勾选和抽奖选项不跨期沿用。
        data = default_config(data.get("web_cookie", ""), data.get("web_authorized_at", ""))
    if isinstance(data, dict):
        data.pop("wegame_copy_date", None)
        for field in ("enabled", "known"):
            if isinstance(data.get(field), list):
                data[field] = [key for key in data[field] if key not in ("wegame26", "arena26", "xinyue_cup", "xinyue_festival")]
    config = validate_config(data)
    assistant_default = not config["web_cookie"] and config["enabled"] == ["chronicle"]
    if "known" not in data:
        # 用上一版默认目录识别未修改的账户，避免后续活动到期影响迁移结果。
        previous = ["chronicle", "phone", "festival26", "guide26", "gbot26", "xinyue"]
        if set(previous) <= set(config["enabled"]) or assistant_default:
            config["known"] = []
        else:
            config["known"] = previous + ["daoju"]
    # 旧版未授权官网时默认只开编年史，已授权时默认全选。保留用户自定义的清单。
    if not config["known"] and data.keys().isdisjoint(JIANBAO_SWITCHES):
        active = set(default_activities())
        if ("jianbao26" in active and "jianbao26" not in config["enabled"]
                and (assistant_default or active - {"jianbao26"} <= set(config["enabled"]))):
            config["enabled"].append("jianbao26")
    return config


def _validate_selection(data):
    # v0.5.0 尚无鉴宝选项，后续版本逐项加入抽奖、分享和点赞。
    if isinstance(data, dict):
        data = {**dict.fromkeys(JIANBAO_SWITCHES, True), **data}
    if not isinstance(data, dict) or data.keys() != set(SHARED_FIELDS):
        raise ValueError("全局活动配置字段不完整或包含账户信息")
    validate_config(data)
    if not set(data["enabled"]).issubset(data["known"]):
        raise ValueError("已选活动不在配置清单中")
    return data


def load_shared_config(root):
    try:
        data = read_json(root / SHARED_FILE)
    except FileNotFoundError:
        return None
    legacy = isinstance(data, dict) and "jianbao_draw" not in data
    selection = _validate_selection(data)
    if legacy and "jianbao26" not in selection["known"] and "jianbao26" in default_activities():
        selection["known"].append("jianbao26")
        if selection["enabled"]:  # 保留用户已清空的清单。
            selection["enabled"].append("jianbao26")
    return selection


def save_shared_config(root, selection):
    write_json(root / SHARED_FILE, _validate_selection(selection), secret=True)


def initial_selection(root, accounts):
    """首次打开时沿用各账户明确取消的项，用户保存前不改变执行范围。"""
    saved = load_shared_config(root)
    if saved is not None:
        return saved
    disabled = set()
    switches = dict.fromkeys(SWITCHES, True)
    for account in accounts:
        try:
            old = _load_account(root / "accounts" / account["id"])
        except (ValueError, OSError):
            continue
        disabled.update(set(old["known"]) - set(old["enabled"]))
        for key in SWITCHES:
            switches[key] &= old[key]
    active = default_activities()
    return {"enabled": [key for key in active if key not in disabled],
            "known": active + sorted(disabled - set(active)), **switches}


def load_config(directory):
    """界面、定时与独立工作进程从同一份清单读取活动，授权只取本账户。"""
    config = _load_account(directory)
    if directory.parent.name == "accounts":
        shared = load_shared_config(directory.parent.parent)
        if shared is not None:
            config.update(shared)
    return config


def save_config(directory, config):
    data = validate_config(config)
    if directory.parent.name == "accounts" and (directory.parent.parent / SHARED_FILE).is_file():
        for key in SHARED_FIELDS:
            del data[key]
    write_json(directory / "activity_settings.json", data, secret=True)


def save_team_preferences(directory, partner_id, invitation):
    if partner_id and partner_id == directory.name:
        raise ValueError("请选择其他账户作为心悦搭档")
    save_config(directory, {**_load_account(directory), "xinyue_partner": partner_id,
                            "xinyue_invitation": invitation})


def clear_service_error(directory, service):
    """更新对应授权后，旧登录的失败标记失效，其他账户和服务保持不变。"""
    path = directory / "result.json"
    try:
        result = read_json(path)
    except (OSError, ValueError):
        return
    errors = result.get("service_errors") if isinstance(result, dict) else None
    if isinstance(errors, dict) and service in errors:
        del errors[service]
        write_json(path, result, secret=True)


def save_daoju_authorization(directory, cookie):
    """道聚城单独授权不覆盖主活动的 QQ 互联授权和勾选项。"""
    account = read_json(directory / "session.json")
    values = require_cookie_identity(cookie, account["uin"])
    if not values.get("uin") or not values.get("skey"):
        raise ActivityError("请使用同一 QQ 完成道聚城授权")
    save_config(directory, {**_load_account(directory), "daoju_cookie": cookie})
    clear_service_error(directory, "daoju")


def save_account_authorization(directory, cookie):
    """只允许给当前目录中的同一 QQ 保存官网授权。"""
    account = read_json(directory / "session.json")
    values = require_cookie_identity(cookie, account["uin"])
    if not has_web_grant(values):
        raise ActivityError("官网未授予网页访问权限")
    config = _load_account(directory)
    if not config["web_cookie"] and not config["known"]:
        config.update(enabled=default_activities(), lottery=True)
    save_config(directory, {**config, "web_cookie": cookie,
                            "web_authorized_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    if values.get("acctype") == "qc" and values.get("access_token"):
        clear_service_error(directory, "xinyue")
    if not config["daoju_cookie"] and values.get("skey"):
        clear_service_error(directory, "daoju")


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
