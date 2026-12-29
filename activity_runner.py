"""按活动清单串行执行，各账户使用自己的登录与领奖记录。"""
from activity_catalog import WEB_ACTIVITIES, available_activities, beijing_stamp, custom_activity_catalog
from activity_benefits import STEPS, run_benefits
from activity_custom import run_custom
from activity_config import load_config
from activity_http import ActivityError, ActivityHttp, run_step
from activity_rules import load_rules
from activity_tasks import planned_tasks
from desktop_storage import read_json
from desktop_tasks import normalize_tasks
from datetime import datetime
from hashlib import sha256


RECOVERY_KEYS = {"chronicle", "phone", "festival26", "guide26", "dxl26", "jianbao26", "daoju", "xinyue"}
SERVICE_AUTH = {
    "daoju": ("道聚城授权", "缺少 uin", "跳转至登录页"),
    "forum": ("论坛登录失效", "重新登录论坛", "并确认身份", "该论坛昵称已关联其他本机账户"),
    "xinyue": ("心悦授权失效", "QQ 互联授权", "请先完成官网授权", "缺少 uin"),
}


def _recovery_keys(directory):
    try:
        result = read_json(directory / "result.json")
    except FileNotFoundError:
        return set()
    if not isinstance(result, dict) or result.get("recovery_day") != beijing_stamp()[:10]:
        return set()
    keys = result.get("recoverable")
    if not isinstance(keys, list) or result.get("auth_expired"):
        return set()
    return {key for key in RECOVERY_KEYS if key in keys}


def _recover(key, http, url, session, config, summary, directory):
    if key == "chronicle":
        from activity_chronicle import run_chronicle_recovery
        run_chronicle_recovery(summary)
    elif key == "jianbao26":
        from activity_jianbao import run_jianbao
        run_jianbao(http, session, summary, check_only=False, draw=False, recovery=True)
    elif key == "daoju":
        from activity_daoju import run_daoju_recovery
        run_daoju_recovery(http, session, config, summary)
    elif key == "xinyue":
        from activity_xinyue import run_xinyue_recovery
        run_xinyue_recovery(http, session, config, summary)
    elif key in RECOVERY_KEYS:
        if summary.get("web_auth_expired"):
            raise ActivityError("网页授权已过期，跳过复查")
        from activity_ide import IdeActivity
        IdeActivity(http, key, url, session, config, directory=directory).recover(summary)


def _can_follow_up(key, summary, pending):
    if summary.get("rate_limited") or summary.get("auth_expired"):
        return False
    if key in WEB_ACTIVITIES and key != "daoju" and summary.get("web_auth_expired"):
        return False
    return not any(word in message for message in pending for word in
                   ("频繁", "限流", "HTTP 429", "人数过多", "授权失效", "扫码", "维护", "登录失效"))


def _needs_recovery(key, summary, pending):
    if key not in RECOVERY_KEYS or not _can_follow_up(key, summary, pending):
        return False
    if key == "jianbao26":
        # 只复查已确认可补的任务或累计奖励，不因网络异常重试。
        return summary.get("needs_recovery") is True
    if summary.get("network_failure") and key != "xinyue":
        # 复查时先查实时状态。心悦仅允许已确认运镖条件不足的任务进入复查。
        return True
    if key == "chronicle":
        return bool(pending) or any(task[field] in ("未完成", "待领取")
                                    for task in summary.get("tasks", ())
                                    for field in ("my_status", "partner_status"))
    if key == "xinyue":
        return bool(summary.get("escort_pending"))
    if key == "daoju" and pending and "daoju_balance" in summary:
        return True
    return bool(summary.get("needs_recovery"))


def _auto_rewards(directory, key, http, session, config, summary, pending):
    # 每项活动先核实本次查询成功，游戏内进度未达标不影响已确认的独立计划。
    required = {"chronicle": "fragments", "phone": "phone_points", "daoju": "daoju", "xinyue": "xinyue_coins"}
    if (required.get(key) not in summary.get("assets", {}) or summary.get("network_failure")
            or not _can_follow_up(key, summary, pending)):
        return
    if any(word in message for message in pending for word in
           ("未确认", "异常", "网络", "配置", "失效", "已过期", "未知", "HTTP ", "无法", "结果不明")):
        return
    from activity_auto_rewards import run_auto_rewards
    count = len(summary.get("receipts", ()))
    run_auto_rewards(directory, key, http, session, config, summary)
    if key == "phone" and len(summary.get("receipts", ())) > count:
        summary.pop("needs_recovery", None)


def run_activities(directory, check_only=False, details_only=False, only=None, *, recovery=False, show_share=None,
                   renew=None, collect_only=False):
    if collect_only and (only != "jianbao26" or check_only or details_only or recovery):
        raise ActivityError("手动点赞后的领帖操作只适用于单独执行鉴宝")
    if recovery and (only is not None or check_only or details_only):
        raise ActivityError("补领不能与其他操作同时执行")
    config = load_config(directory)
    rules = load_rules()
    catalog = available_activities() | custom_activity_catalog(rules=rules)
    if only is not None:
        if only not in catalog or only not in config["enabled"]:
            raise ActivityError("活动已经结束或未勾选，请重新查看活动配置")
        config["enabled"] = [only]
    if details_only:
        check_only = True
        config = {**config, "enabled": ["chronicle"]}
    summary = {"actions": [], "pending": [], "exp_total": None, "activities": [],
               "recoverable": [], "recovery_day": beijing_stamp()[:10], "service_errors": {},
               "web_auth_fingerprint": sha256(config["web_cookie"].encode()).hexdigest()}
    if recovery:
        eligible = _recovery_keys(directory)
        config["enabled"] = [key for key in config["enabled"] if key in catalog and key in eligible]
        if not config["enabled"]:
            print("今天暂无可自动补领项。若尚未执行，请先正常领奖。", flush=True)
            return summary
    session = read_json(directory / "session.json")
    if any(not session.get(key) for key in ("userId", "uin", "token")):
        raise ActivityError("助手登录态字段不完整，请重新扫码")
    if not check_only and not catalog.keys() & set(config["enabled"]):
        raise ActivityError("当前没有可领取的活动，请在活动配置中勾选")
    http = ActivityHttp()
    try:
        for key in catalog:
            if key not in config["enabled"]:
                continue
            name, deadline, url = catalog[key]
            http.deadline = deadline
            summary.pop("needs_recovery", None)
            summary.pop("rate_limited", None)
            summary.pop("network_failure", None)
            if not details_only:
                print(f"\n{'复查补领' if recovery else '开始活动'}：{name}", flush=True)
            before = len(summary["pending"])
            action_start = len(summary["actions"])
            def execute():
                if key in WEB_ACTIVITIES and key != "daoju" and not config["web_cookie"]:
                    raise ActivityError("本账户未授权，已跳过。请点击“补齐授权”更新官网授权")
                if recovery:
                    return _recover(key, http, url, session, config, summary, directory)
                if key == "chronicle":
                    import daily
                    import peak_client as pc
                    from activity_chronicle import auto_pair_chronicle, refresh_partner_status, run_chronicle_extras
                    pair = not check_only and config["chronicle_auto_pair"]
                    partner = auto_pair_chronicle if pair else refresh_partner_status
                    run_step(summary, "核对并配对编年史搭档" if pair else "查询编年史搭档",
                             lambda: partner(directory, pc.call, session), quiet_success=True)
                    if summary.get("auth_expired") or summary.get("rate_limited"):
                        return
                    if details_only:
                        tasks = daily.merged_tasks()
                        summary["tasks"] = normalize_tasks(tasks)
                        summary["tasks_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        from activity_http import ensure_success
                        top = ensure_success(pc.call("POST", "/yoyo/dnf/getuseractivitytopinfo")).get("data", {})
                        summary["exp_total"] = top.get("totalExp")
                        summary["level"] = top.get("level")
                        if str(top.get("point")).isdecimal():
                            summary.setdefault("assets", {})["fragments"] = int(top["point"])
                        return
                    # 先只读验证登录，失效时停止本活动，避免连续错误和误报 KeyError。
                    daily.merged_tasks()
                    result = run_step(summary, "编年有礼日常任务", lambda: daily.run(check_only=check_only))
                    if result:
                        summary["actions"].extend(result["actions"])
                        summary["pending"].extend(result["pending"])
                        for message in result["pending"]:
                            print(message, flush=True)
                        summary["exp_total"] = result.get("exp_total")
                        summary["level"] = result.get("level")
                        summary.setdefault("assets", {}).update(result.get("assets", {}))
                        summary.setdefault("receipts", []).extend(result.get("receipts", []))
                        for flag in ("auth_expired", "rate_limited"):
                            if result.get(flag):
                                summary[flag] = True
                    if summary.get("auth_expired") or summary.get("rate_limited"):
                        return
                    run_chronicle_extras(summary, check_only)
                    if summary.get("auth_expired") or summary.get("rate_limited"):
                        return
                    # 补充领奖流程完成后重新查询，避免把领奖前状态作为最终结果。
                    tasks = run_step(summary, "刷新每日任务详情", daily.merged_tasks)
                    if tasks is not None:
                        summary["tasks"] = normalize_tasks(tasks)
                        summary["tasks_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                elif key == "jianbao26":
                    from activity_jianbao import run_jianbao
                    run_jianbao(http, session, summary, check_only=check_only, draw=config["jianbao_draw"],
                                directory=directory, auto_like=config["jianbao_like"], collect_only=collect_only,
                                show_share=show_share if config["jianbao_share"] else None,
                                renew=renew if only == key and not check_only else None)
                elif key == "forum":
                    from activity_forum import run_forum
                    if run_forum(directory, check_only) is True and not check_only:
                        summary.setdefault("receipts", []).append("论坛每日签到")
                elif key in STEPS:
                    run_benefits(http, key, session, config, summary, check_only, directory=directory)
                elif key in rules:
                    if summary.get("web_auth_expired"):
                        raise ActivityError("网页授权已过期，跳过本活动，请重新扫码")
                    run_custom(http, rules[key], session, config, summary, check_only)
                elif summary.get("web_auth_expired"):
                    raise ActivityError("网页授权已过期，跳过本活动，请重新扫码")
                else:
                    from activity_ide import IdeActivity
                    IdeActivity(http, key, url, session, config, directory=directory).run(summary, check_only)
                if not check_only:
                    _auto_rewards(directory, key, http, session, config, summary, summary["pending"][before:])
            run_step(summary, "只读查询任务详情" if details_only else name, execute, quiet_success=details_only,
                     success="进度已核对" if key == "jianbao26" else "完成")
            pending = summary["pending"][before:]
            if any(hint in message for message in pending for hint in SERVICE_AUTH.get(key, ())):
                summary["service_errors"][key] = "需重新授权"
            if not check_only and _needs_recovery(key, summary, pending):
                summary["recoverable"].append(key)
            if not details_only:
                records = [{"action": item["action"],
                            "result": item["result"] if isinstance(item["result"], str) else "完成"}
                           for item in summary["actions"][action_start:]]
                records.extend({"action": message, "result": "待处理"} for message in summary["pending"][before:])
                summary.setdefault("activity_tasks", {})[key] = records
                if key in rules:
                    summary.setdefault("custom_plans", {})[key] = list(planned_tasks(key, rules))
            status = "有待处理项" if pending else "检查完成" if check_only else "执行完成"
            if key == "jianbao26" and not pending:
                from activity_jianbao import INTERACTION_PENDING
                interactions = summary.get("jianbao_interactions", {})
                status = "、".join(label for task, label in INTERACTION_PENDING.items()
                                  if interactions.get(task) == 0) or status
            summary["activities"].append({"id": key, "name": name, "status": status})
    finally:
        http.session.close()
    summary.pop("needs_recovery", None)
    summary.pop("rate_limited", None)
    summary.pop("network_failure", None)
    return summary
