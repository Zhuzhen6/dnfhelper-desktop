"""独立刷新已启用活动的余额和当前账户的黑钻到期日。"""
from datetime import date, datetime

import credit_diamond
import desktop_overview
from activity_benefits import AUTH_ERRORS
from activity_catalog import ACTIVITIES, BEIJING, beijing_stamp
from activity_config import load_config
from activity_daoju import AUTH_HINT, daoju_balance
from activity_daoju_web import DaojuLoginRequired, daoju_nickname, web_balance
from activity_forum import forum_linked
from activity_http import (ActivityError, ActivityHttp, AssistantAuthError, WebAuthError, ensure_success,
                           has_web_grant, require_cookie_identity)
from activity_ide import IdeActivity
from activity_rewards import phone_state
from activity_xinyue import query_xinyue_status
from desktop_storage import read_json


def _fragments(session):
    if not session.get("token") or not session.get("userId"):
        raise AssistantAuthError("助手登录不完整")
    from peak_client import call
    reply = call("POST", "/yoyo/dnf/getuseractivitytopinfo", session=session)
    top = ensure_success(reply).get("data")
    if (not isinstance(top, dict) or top.get("isClose", False) not in (False, "0", "false")
            or not str(top.get("point")).isdecimal()):
        raise ValueError
    return {"fragments": int(top["point"])}


def _xinyue(http, session, settings):
    status = query_xinyue_status(http, session, settings)
    return {"xinyue_level": status["member"], "xinyue_team": status["team_size"],
            "xinyue_points": status["points"], "xinyue_coins": status["coins"],
            "xinyue_tickets": status["tickets"]}


def _phone(http, session, settings):
    if not has_web_grant(require_cookie_identity(settings["web_cookie"], session["uin"])):
        raise WebAuthError("未授权")
    activity = IdeActivity(http, "phone", ACTIVITIES["phone"][2], session, settings)
    return {"phone_points": phone_state(activity)[0]}


def _expiry(value):
    return value if value == "未开通" else date.fromisoformat(value[:10]).isoformat()


def _cached_service(directory, owner, kind):
    """只复用首页已确认属于同一 QQ、北京时间当天的查询结果。"""
    _, _, filename, field = credit_diamond.SERVICES[kind]
    try:
        data = read_json(directory / filename)
        if not owner or credit_diamond._owner(data["uin"]) != owner:
            return None
        updated = datetime.fromtimestamp(data["updated_at"], BEIJING)
        if updated.date().isoformat() == beijing_stamp()[:10]:
            return _expiry(data[field]) if kind == "diamond" else data[field]
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        pass
    return None


def cached_credit(directory, uin):
    value = str(_cached_service(directory, credit_diamond._owner(uin), "credit"))
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 4 else None


def cached_diamond(directory, owner):
    return _cached_service(directory, owner, "diamond")


def _diamond(directory, owner):
    cached = cached_diamond(directory, owner)
    if cached is not None:
        return {"diamond": cached}
    value = credit_diamond._query_saved(directory, "diamond", owner)
    if not value:
        raise credit_diamond.GrantRequired
    return {"diamond": _expiry(value)}


def _failure(error):
    # 接口错误可能包含账户、请求参数和授权值，日志只使用本地提示。
    if isinstance(error, DaojuLoginRequired):
        return "待登录", "请在“补齐授权”中选“单独更新”→“快捷查聚豆”，点击本人 QQ 头像"
    code = str(getattr(error, "code", None) or getattr(getattr(error, "response", None), "status_code", ""))
    message = str(error) if isinstance(error, ActivityError) else ""
    if code in {"429", "190001", "99999", "-9999"} or any(s in message for s in ("频繁", "限流", "人数过多")):
        return "请求频繁", "请稍后再试"
    if (isinstance(error, (credit_diamond.GrantRequired, AssistantAuthError, WebAuthError, SystemExit))
            or code in AUTH_ERRORS or code in {"403", "-30003"}
            or any(s in message for s in ("授权", "Cookie", "扫码", "HTTP 401", "HTTP 403"))):
        return "未授权", "请点击“补齐授权”"
    if "绑定" in message:
        return "需绑定", "请在官方活动页确认绑定"
    return "查询失败", "网络连接失败，请稍后重试" if isinstance(error, OSError) else "请稍后重试"


def quick_daoju(directory):
    settings = load_config(directory)
    if "daoju" not in desktop_overview.active_asset_groups(settings):
        raise ActivityError("请先在活动配置中启用道聚城")
    session = read_json(directory / "session.json")
    balance = web_balance(directory, visible=True)
    if balance is None:
        print("已跳过快捷查聚豆。", flush=True)
        return 4
    row = desktop_overview.read_overview(directory)
    if read_json(directory / "session.json").get("uin") != session.get("uin"):
        raise ActivityError("账户已切换，未保存本次查询")
    try:
        result = read_json(directory / "result.json")
    except FileNotFoundError:
        result = {}
    needs_grant = desktop_overview.daoju_needs_grant(row, session, result, settings)
    desktop_overview.record_assets(directory, {"daoju": balance}, daoju_web_only=needs_grant)
    print(f"[道聚城官网] 聚豆 {balance}，仅查询余额。", flush=True)
    return 0


def refresh_assets(directory, *, stale_only=False, after_login=False) -> int:
    try:
        session = read_json(directory / "session.json")
        owner = credit_diamond._owner(session.get("uin")) if isinstance(session, dict) else ""
        if not owner.isdecimal():
            raise ValueError
    except (ValueError, OSError):
        print("未能读取当前账户，请重新扫码登录。", flush=True)
        return 2

    assets, errors = {}, {}
    failures = 0
    web_only = False

    def daoju():
        nonlocal web_only
        try:
            return {"daoju": daoju_balance(http, session, settings)}
        except ActivityError as error:
            if (str(error) != AUTH_HINT or not daoju_nickname(session)
                    or not forum_linked(directory) or not (directory / "forum_browser").is_dir()):
                raise
        balance = web_balance(directory)
        web_only = True
        print("道聚城官网仅查询余额，签到与兑换需单独授权。", flush=True)
        return {"daoju": balance}

    def query(group, name, callback):
        nonlocal failures
        fields = desktop_overview.ASSET_GROUPS[group]
        try:
            values = callback()
            detail = " · ".join(f"{desktop_overview.FIELDS[key]} {values[key]}" +
                                ("/2" if key == "xinyue_team" else "") for key in fields)
        except (ActivityError, credit_diamond.GrantRequired, OSError, RuntimeError, ValueError,
                KeyError, TypeError, IndexError, AttributeError, SystemExit) as error:
            failures += 1
            status, hint = _failure(error)
            errors.update(dict.fromkeys(fields, status))
            print(f"[{name}] {status}，{hint}", flush=True)
        else:
            assets.update(values)
            print(f"[{name}] {detail}", flush=True)

    try:
        settings = load_config(directory)
        enabled = (desktop_overview.due_asset_groups(directory, settings) if stale_only
                   else desktop_overview.active_asset_groups(settings))
        # 登录后的刷新可能排在本人刚完成的网页查询之后。保留新结果，避免关窗后立即提示重登。
        if (after_login and "daoju" in enabled and desktop_overview.read_overview(directory).get("daoju_web_only")
                and "daoju" not in desktop_overview.due_asset_groups(directory, settings)):
            enabled.remove("daoju")
            print("沿用刚从道聚城官网确认的聚豆余额。", flush=True)
        if stale_only:
            fresh = desktop_overview.active_asset_groups(settings) - enabled
            retained = sum(len(desktop_overview.ASSET_GROUPS[group]) for group in fresh)
            if retained:
                print(f"沿用 {retained} 项近期资产记录，仅补查缺失、过期或上次失败的项目。", flush=True)
    except (OSError, ValueError):
        print("无法读取活动配置或资产记录，请检查后重试。", flush=True)
        if stale_only:
            return 2
        failures += 1
        enabled = {"diamond"}
    if not enabled:
        return 0

    http = ActivityHttp()
    try:
        if "chronicle" in enabled:
            query("chronicle", "编年史", lambda: _fragments(session))
        if "phone" in enabled:
            query("phone", "手机绑定", lambda: _phone(http, session, settings))
        if "xinyue" in enabled:
            query("xinyue", "心悦", lambda: _xinyue(http, session, settings))
        if "daoju" in enabled:
            query("daoju", "道聚城", daoju)
        if "diamond" in enabled:
            query("diamond", "黑钻", lambda: _diamond(directory, owner))
    finally:
        http.session.close()

    if assets or errors:
        try:
            current = read_json(directory / "session.json")
            if not isinstance(current, dict) or credit_diamond._owner(current.get("uin")) != owner:
                print("账户已切换，未保存本次查询。", flush=True)
                return 2
            desktop_overview.record_assets(directory, assets, errors=errors, daoju_web_only=web_only)
        except (OSError, ValueError, TypeError, KeyError):
            print("无法保存资产记录，请检查本地记录和目录写入权限。", flush=True)
            return 2
    if stale_only and failures and not assets:
        print(f"本次补查的 {failures} 项查询仍待处理，已保留原有资产记录。", flush=True)
    else:
        print(f"本次更新 {len(assets)} 项资产，{failures} 项查询待处理。", flush=True)
    return 1 if failures else 0
