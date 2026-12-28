"""按账户和资源分别授权自动兑换，提交前记账，未知结果须人工核对。"""
import calendar
import os
from contextlib import contextmanager
from datetime import date

from activity_catalog import available_activities, beijing_now
from activity_http import ActivityError, run_step
from desktop_storage import read_json, write_json


SLOTS = {
    "chronicle": ("chronicle", "chronicle_draw"),
    "phone": ("phone",),
    "daoju": ("daoju",),
    "xinyue": ("xinyue_coins", "xinyue_points", "xinyue_draw"),
}
FILENAME = "auto_rewards.json"
BALANCES = {"chronicle": "fragments", "chronicle_draw": "fragments", "phone": "phone_points",
            "daoju": "daoju", "xinyue_draw": "xinyue_tickets", "xinyue_coins": "xinyue_coins",
            "xinyue_points": "xinyue_points"}


def slot_for(key, item):
    if key == "xinyue":
        slot = "xinyue_" + item.key.split(":")[0]
    else:
        slot = "chronicle_draw" if key == "chronicle" and item.key == "draw" else key
    if slot not in SLOTS.get(key, ()):
        raise ActivityError("不支持该自动兑换项目")
    return slot


def limit_for(slot):
    return {"phone": 1, "chronicle_draw": 100, "xinyue_draw": 930}.get(slot, 31)


def _account(session):
    account = str(session.get("uin", "")).lstrip("o0")
    if not account.isdecimal():
        raise ActivityError("无法核对自动兑换账户，请重新扫码")
    return account


def _role(key, session, role):
    assistant_role = key in ("chronicle", "daoju")
    if assistant_role:
        if session.get("roleConfirmed") is False:
            raise ActivityError("助手主角色不明确，请在角色管理中选择首选角色")
        role = (session.get("sPartition"), session.get("sRoleId"))
    if isinstance(role, tuple):
        role = ":".join(map(str, role))
    parts = str(role).split(":")
    if len(parts) != 2 or not all(part.isdecimal() and int(part) > 0 for part in parts):
        raise ActivityError("无法确认绑定角色，请刷新后再试")
    if assistant_role:
        unique = str(session.get("uniqueRoleId") or "")
        if not unique or ":" in unique or any(ch.isspace() for ch in unique):
            raise ActivityError("助手角色编号不完整，请重新扫码后再设置自动兑换")
        return f"{role}:{unique}"
    return role


def _check_limits(slot, reserve, limit, cost):
    if type(limit) is not int or not 1 <= limit <= limit_for(slot):
        raise ActivityError(f"每月上限需为 1 至 {limit_for(slot)} 次")
    if type(reserve) is not int or reserve < 0 or type(cost) is not int or cost <= 0:
        raise ActivityError("保留数量或价格无效")
    if slot == "phone" and reserve + cost > 6:
        raise ActivityError(f"满 6 分兑换后最多可保留 {6 - cost} 积分")


def make_plan(key, item, session, role, reserve, limit):
    if item.label.startswith("参考 · "):
        raise ActivityError("价格尚未核实，不能设置自动兑换")
    slot = slot_for(key, item)
    _check_limits(slot, reserve, limit, item.cost)
    return {"enabled": True, "account": _account(session), "role": _role(key, session, role),
            "item": item.key, "label": item.label, "cost": item.cost, "unit": item.unit,
            "limit": limit, "reserve": reserve}


def load_plans(directory):
    try:
        plans = read_json(directory / FILENAME)
    except FileNotFoundError:
        return {}
    if not isinstance(plans, dict) or not all(isinstance(row, dict) for row in plans.values()):
        raise ActivityError("自动兑换配置无法识别，未执行")
    return plans


def _active(plans, key):
    return {s: plans[s] for s in SLOTS.get(key, ()) if plans.get(s, {}).get("enabled") is True}


def has_auto_reward(directory, key):
    return directory is not None and bool(_active(load_plans(directory), key))


@contextmanager
def _locked(directory):
    # 独立工作进程也必须串行读取和写入次数，进程退出时由操作系统释放锁。
    with (directory / "auto_rewards.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ActivityError("本账户正在执行自动兑换，请稍后再试") from error
        yield


def save_plan(directory, slot, plan, *, reviewed=False):
    """更换商品、停用再启用均保留当月计数。未知结果先核对再恢复。"""
    with _locked(directory):
        plans = load_plans(directory)
        old = plans.get(slot, {})
        if plan is None:
            old["enabled"] = False
            if reviewed:
                old["pending"] = False
        else:
            if old.get("pending") and not reviewed:
                raise ActivityError("上次提交结果不明，请先到官网核对记录")
            plans[slot] = {**plan, "date": old.get("date", ""), "used": old.get("used", 0), "pending": False}
        write_json(directory / FILENAME, plans, secret=True)


def _run(directory, key, http, session, config, summary):
    from activity_rewards import query_choices, redeem

    plans = load_plans(directory)
    active = _active(plans, key)
    now = beijing_now()
    today = now.date().isoformat()
    if key not in available_activities(now):
        raise ActivityError("活动未开放，已跳过自动兑换")
    for slot, plan in active.items():
        if plan["pending"] is not False:
            raise ActivityError(f"「{plan['label']}」上次提交结果不明，请核对记录后重新确认自动兑换")
        if plan["account"] != _account(session):
            raise ActivityError("自动兑换账户已变化，请重新确认")
        if key in ("chronicle", "daoju") and plan["role"] != _role(key, session, None):
            raise ActivityError("助手主角色已变化，请重新确认自动兑换")
        _check_limits(slot, plan["reserve"], plan["limit"], plan["cost"])
        if (type(plan["used"]) is not int or not 0 <= plan["used"] <= limit_for(slot)
                or bool(plan["date"]) != bool(plan["used"]) or plan["date"] > today
                or plan["date"] and date.fromisoformat(plan["date"]).isoformat() != plan["date"]):
            raise ActivityError("自动兑换执行记录异常，请检查时间和配置")

    choices = None
    for slot, plan in active.items():
        used = plan["used"] if plan["date"][:7] == today[:7] else 0
        if plan["date"] == today or used >= plan["limit"]:
            continue
        if slot == "chronicle_draw" and now.day != calendar.monthrange(now.year, now.month)[1]:
            continue
        assets = summary.setdefault("assets", {})
        if choices is None or key == "chronicle":
            _, choices, role = query_choices(key, http, session, config, assets=assets, automatic=True)
        if _role(key, session, role) != plan["role"]:
            raise ActivityError("绑定角色已变化，请重新确认自动兑换")
        item = next((row for row in choices if row.key == plan["item"]), None)
        if (not item or slot_for(key, item) != slot or
                (item.label, item.cost, item.unit) != (plan["label"], plan["cost"], plan["unit"])):
            raise ActivityError(f"「{plan['label']}」不可用或价格已变化，请在兑换窗口核实")
        reserve = plan["reserve"]
        if key == "chronicle":
            reserve = max(row["reserve"] for row in active.values())
        balance = assets[BALANCES[slot]]
        count = min(item.maximum, plan["limit"] - used, (balance - reserve) // item.cost)
        if slot not in ("chronicle_draw", "xinyue_draw"):
            count = min(count, 1)
        if count <= 0:
            print(f"「{item.label}」未满足余额或兑换条件，未自动兑换", flush=True)
            continue

        submissions = 0

        def before_submit():
            nonlocal submissions
            # 整批预占额度。即使进程在第一个请求后退出，重启也不会重发。
            if submissions >= count or beijing_now().date() != now.date():
                raise ActivityError("自动兑换已提交或日期已变化，已停止")
            if not submissions:
                plan.update(date=today, used=used + count, pending=True)
                try:
                    write_json(directory / FILENAME, plans, secret=True)
                except (OSError, ValueError) as error:
                    raise ActivityError("无法保存自动兑换记录，未提交，请检查账户目录") from error
            submissions += 1

        try:
            result = redeem(key, http, session, config, item, count, role, reserve=reserve,
                            assets=assets, before_submit=before_submit)
        except (Exception, SystemExit) as error:
            if submissions:
                # 请求可能已扣费，不能将请求前的余额记成最新值。
                assets.pop(BALANCES[slot], None)
                message = str(error) if isinstance(error, ActivityError) else "未确认提交结果"
                raise ActivityError(f"{message}。自动兑换已暂停，请先核对记录，勿重复提交") from error
            raise
        if submissions:
            summary.setdefault("receipts", []).append(f"自动 · {item.label} × {count}")
            plan["pending"] = False
            try:
                write_json(directory / FILENAME, plans, secret=True)
            except (OSError, ValueError) as error:
                raise ActivityError(f"{result}。记录保存失败，自动兑换已暂停，请核对记录") from error
        print(result, flush=True)


def run_auto_rewards(directory, key, http, session, config, summary):
    if (key not in SLOTS or summary.get("auth_expired")
            or (key != "chronicle" and not (key == "daoju" and config.get("daoju_cookie"))
                and summary.get("web_auth_expired"))
            or not (directory / FILENAME).is_file()):
        return

    def execute():
        with _locked(directory):
            _run(directory, key, http, session, config, summary)

    try:
        active = has_auto_reward(directory, key)
    except (ActivityError, OSError, ValueError):
        summary["pending"].append("无法读取自动兑换配置，本次未执行，请检查账户目录")
        return
    if active:
        run_step(summary, "自动兑换与抽奖", execute)
