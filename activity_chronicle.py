"""编年史搭档绑定、任务与等级奖励。"""
import re
from calendar import monthrange

import requests

from activity_catalog import beijing_now
from activity_config import load_config
from activity_http import ActivityError, AssistantAuthError, ensure_success, run_step
from desktop_storage import account_directory, read_json, write_json
from desktop_tasks import OBSOLETE_TOPIC_TASK_ID, normalize_tasks


PARTNER_STATUS_FILE = "chronicle_partner.json"
MONTHLY_STATUS_FILE = "chronicle_monthly.json"
MONTHLY_LABEL = "编年月累签头像框"


def _receipt_conflict(reply):
    message = " ".join(str(reply.get(k, "")) for k in ("msg", "message", "returnMsg", "sMsg"))
    return any(word in message for word in ("已领", "已经领", "领取过", "重复", "没有可领", "无可领",
                                            "未领", "未完成", "未达", "失败", "异常", "错误"))


def record_chronicle_receipt(summary, label, reply, *, task=False, batch=False):
    """任务返回新的经验总数，礼包返回 200，批量领取另需确认实际发放数。"""
    if not isinstance(reply, dict):
        return
    try:
        ensure_success(reply)
    except ActivityError:
        return
    if _receipt_conflict(reply):
        return
    if task:
        # doactionincrexp 未达标时同样会返回成功码，data 为 0。
        if (not any(str(reply.get(key)) == "0" for key in ("returnCode", "result"))
                or not str(reply.get("data")).isdecimal() or int(reply["data"]) <= 0):
            return
    elif str(reply.get("code") or reply.get("result")) != "200":
        return
    if batch:
        count = reply.get("sendNum")
        if not str(count).isdecimal() or int(count) <= 0:
            return
        label += f" × {int(count)}"
    summary.setdefault("receipts", []).append(label)


def read_partner_status(directory):
    try:
        status = read_json(directory / PARTNER_STATUS_FILE)
        return status if isinstance(status, dict) else {}
    except (OSError, ValueError):
        return {}


def current_partner_status(status, session, month):
    if status.get("month") == month and status.get("user_id") == str(session.get("userId") or ""):
        paired = status.get("paired")
        if isinstance(paired, bool):
            return paired
    return None


def save_partner_status(directory, session, month, paired, *, attempted=None):
    status = {"month": month, "user_id": str(session["userId"]), "paired": paired}
    if attempted is None:
        previous = read_partner_status(directory)
        if previous.get("month") == month and previous.get("user_id") == status["user_id"]:
            attempted = previous.get("attempted")
    if attempted:
        status["attempted"] = attempted
    write_json(directory / PARTNER_STATUS_FILE, status, secret=True)


def refresh_partner_status(directory, call, session):
    month = beijing_now().strftime("%Y-%m")
    paired = None
    try:
        partner = partner_user_id(call, session)
        paired = bool(partner)
        return partner
    finally:
        save_partner_status(directory, session, month, paired)


def partner_user_id(call, session):
    reply = call("POST", "/yoyo/dnf/getusertasklist", session=session)
    data = ensure_success(reply).get("data") if isinstance(reply, dict) else None
    return _partner_id(data)


def _partner_id(data):
    if not isinstance(data, dict):
        raise ActivityError("无法确认当前搭档状态")
    partner_id = str(data.get("pUserId") or "").strip()
    has_partner = str(data.get("hasPartner")).lower()
    if has_partner in ("true", "1") and partner_id not in ("", "0"):
        return partner_id
    if has_partner in ("false", "0") and partner_id in ("", "0"):
        return ""
    raise ActivityError("无法确认当前搭档状态")


def _bind_pair(first_dir, first, second_dir, second, call):
    now = beijing_now()
    for folder, account in ((first_dir, first), (second_dir, second)):
        save_partner_status(folder, account, now.strftime("%Y-%m"), None, attempted=now.date().isoformat())
    # 提交响应丢失也只回查双方，禁止据此再次绑定。
    try:
        call("POST", "/yoyo/dnf/bindUserPartner", {"pUserId": str(second["userId"]), "isBind": "1"},
             session=first)
    except (ActivityError, OSError, requests.RequestException, ValueError):
        print("编年史绑定结果待确认，正在回查双方搭档。", flush=True)
    partners = []
    for folder, account in ((first_dir, first), (second_dir, second)):
        try:
            partners.append(refresh_partner_status(folder, call, account))
        except (ActivityError, OSError, requests.RequestException, ValueError):
            partners.append(None)
    if partners != [str(second["userId"]), str(first["userId"])]:
        raise ActivityError("未能确认双方绑定，今日不再自动提交，请在编年史页面核实")
    return partners[0]


def _auto_enabled(directory):
    config = load_config(directory)
    return "chronicle" in config["enabled"] and config["chronicle_auto_pair"]


def auto_pair_chronicle(directory, call, session):
    """只为本次执行账户匹配一个本机搭档，按北京时间自然日限制不确定的提交。"""
    now = beijing_now()
    day = now.date().isoformat()
    current = refresh_partner_status(directory, call, session)
    if current or not _auto_enabled(directory) or directory.parent.name != "accounts":
        return current
    index = directory.parent.parent / "accounts.json"
    if not index.exists():
        return ""
    accounts = read_json(index)
    if not isinstance(accounts, list) or not any(isinstance(a, dict) and a.get("id") == directory.name for a in accounts):
        raise ActivityError("当前账号不在本机账户列表，已停止自动配对")
    if read_partner_status(directory).get("attempted") == day:
        raise ActivityError("今日已提交过编年史配对，请在助手核实，或确认后手动配对")
    seen_qqs = {str(session["uin"]).lstrip("o0")}
    seen_users = {str(session["userId"])}
    for row in accounts:
        identifier = row.get("id") if isinstance(row, dict) else None
        if not isinstance(identifier, str) or identifier == directory.name or not re.fullmatch("[a-f0-9]{32}", identifier):
            continue
        folder = directory.parent / identifier
        try:
            if not _auto_enabled(folder):
                continue
            other = read_json(folder / "session.json")
            if not isinstance(other, dict) or any(not other.get(k) for k in ("uin", "userId", "token")):
                continue
            qq, user = str(other["uin"]).lstrip("o0"), str(other["userId"])
            if not qq or qq in seen_qqs or user in seen_users:
                continue
            seen_qqs.add(qq)
            seen_users.add(user)
            if refresh_partner_status(folder, call, other) or read_partner_status(folder).get("attempted") == day:
                continue
        except ActivityError as error:
            if error.code == "429" or any(word in str(error) for word in ("频繁", "维护", "稍后再试")):
                raise
            print("候选搭档状态未确认，已跳过。", flush=True)
            continue
        except (OSError, requests.RequestException, ValueError, KeyError):
            print("候选搭档资料或网络不可用，已跳过。", flush=True)
            continue
        # 扫描期间当前账号可能已在其他设备配对，提交前再查一次。
        current = refresh_partner_status(directory, call, session)
        if current or beijing_now().date() != now.date() or not _auto_enabled(directory) or not _auto_enabled(folder):
            return current
        partner = _bind_pair(directory, session, folder, other, call)
        print("编年史已与本机账户配对，双方搭档已确认。", flush=True)
        return partner
    return ""


def pair_local_chronicle_accounts(directory, call):
    summary = {"actions": [], "pending": []}
    accounts = read_json(directory / "accounts.json")
    paired = 0
    waiting = None
    seen_qqs = set()
    seen_user_ids = set()

    for account in accounts:
        name = account["name"]
        identifier = account["id"]
        if not re.fullmatch(r"[a-f0-9]{32}", identifier):
            raise ValueError("账户标识无效")
        account_dir = directory / "accounts" / identifier
        try:
            session = read_json(account_dir / "session.json")
            if not isinstance(session, dict) or any(not session.get(key) for key in ("uin", "userId", "token")):
                raise ValueError("登录态不完整")
        except (OSError, ValueError):
            print(f"{name}：请先扫码登录，已跳过", flush=True)
            continue
        qq = str(session["uin"]).lstrip("o0")
        user_id = str(session["userId"])
        if qq in seen_qqs or user_id in seen_user_ids:
            print(f"{name}：账户重复，已跳过", flush=True)
            continue
        seen_qqs.add(qq)
        seen_user_ids.add(user_id)

        current = run_step(summary, f"查询 {name} 的搭档",
                           lambda: refresh_partner_status(account_dir, call, session), quiet_success=True)
        if current is None:
            continue
        if current:
            print(f"{name}：已有搭档，已保留", flush=True)
            continue
        if waiting is None:
            waiting = name, account_dir, session
            continue

        first_name, first_dir, first_session = waiting
        waiting = None
        label = f"{first_name} 与 {name}"
        if run_step(summary, f"提交并复查 {label}", lambda: _bind_pair(
                first_dir, first_session, account_dir, session, call), quiet_success=True):
            paired += 1
            print(f"{label}：绑定成功", flush=True)

    if waiting is not None:
        print(f"{waiting[0]}：本次落单，保留单人状态", flush=True)
    print(f"本机搭档配对结束，成功 {paired} 对", flush=True)
    return 1 if summary["pending"] else 0


def _send_basic(call, gift, mold):
    return call("GET", "/peak/send/basic", {"isLock": "0", "amsid": gift["sLbCode"],
                "iLbSel1": gift["iLbSel1"], "num": "1", "mold": mold})


def _ready_basic(basic, paired):
    paired = paired and str(basic.get("hasPartner")).lower() in ("1", "true")
    for mold in ("1", "2") if paired else ("1",):
        gifts = basic.get(f"basic{mold}List")
        if not isinstance(gifts, list):
            continue
        seen = set()
        for gift in gifts:
            if (not isinstance(gift, dict) or str(gift.get("isLock")) != "0"
                    or str(gift.get("isUsed")) != "0" or gift.get("SubGifts")
                    or type(gift.get("iLbSel1")) not in (str, int)):
                continue
            code = gift.get("sLbCode")
            if isinstance(code, str) and code.strip() and code not in seen:
                seen.add(code)
                yield mold, gift


def run_chronicle_recovery(summary):
    """只领取当前明确可领的经验和免费礼包，不执行任务、不绑定搭档、不消费。"""
    import daily
    import peak_client as pc

    stopped = False

    def step(name, callback, *args):
        def execute():
            nonlocal stopped
            try:
                result = callback(*args)
                return ensure_success(result) if isinstance(result, dict) else result
            except (ActivityError, OSError) as error:
                if isinstance(error, AssistantAuthError) or str(getattr(error, "code", "")) in {"401", "403", "429"}:
                    stopped = True
                raise
        if not stopped:
            return run_step(summary, name, execute)

    def refresh_assets():
        reply = step("查询编年史等级与碎片", pc.call, "POST", "/yoyo/dnf/getuseractivitytopinfo")
        top = reply.get("data") if isinstance(reply, dict) else None
        if not isinstance(top, dict) or top.get("isClose", False) not in (False, "0", "false"):
            if reply is not None:
                raise ActivityError("编年史未开放或状态未知，已停止复查")
            return False
        for key, field in (("totalExp", "exp_total"), ("level", "level"), ("point", "fragments")):
            if str(top.get(key)).isdecimal():
                target = summary.setdefault("assets", {}) if key == "point" else summary
                target[field] = int(top[key])
        return True

    if not refresh_assets():
        return
    reply = step("复查编年史任务与搭档", pc.call, "POST", "/yoyo/dnf/getusertasklist")
    data = reply.get("data") if isinstance(reply, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("taskList"), list):
        if reply is not None:
            raise ActivityError("编年史任务状态未知，已停止复查")
        return
    paired = bool(run_step(summary, "确认已有搭档", lambda: _partner_id(data), quiet_success=True))
    app_tasks = step("复查编年史 App 任务", daily.task_snapshot_app)
    seen = set()
    for app_view, tasks in ((False, data["taskList"]), (True, app_tasks)):
        if not isinstance(tasks, list):
            continue
        for task in tasks:
            if not isinstance(task, dict):
                continue
            for prefix in ("m", "p") if paired else ("m",):
                identifier = str(task.get(prefix + "ActionId") or "")
                if not identifier.isdecimal() or identifier == OBSOLETE_TOPIC_TASK_ID or identifier in seen:
                    continue
                seen.add(identifier)
                if str(task.get(prefix + "Status")) != "2":
                    continue
                label = ("搭档任务 " if prefix == "p" else "编年史任务 ") + str(task.get("name") or identifier)
                if prefix == "p" and not app_view:
                    result = step(label, pc.call, "POST", "/yoyo/dnf/doactionincrexp", {"actionId": identifier})
                else:
                    result = step(label, pc.claim_task, identifier)
                record_chronicle_receipt(summary, label, result, task=True)

    signs = step("复查已签到礼包", pc.call, "POST", "/yoyo/dnf/getmonthsigngifts")
    calendar = signs.get("data") if isinstance(signs, dict) else None
    today = beijing_now().date().isoformat()
    if isinstance(calendar, dict):
        for day, gift in calendar.items():
            if (isinstance(gift, dict) and isinstance(day, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
                    and today[:8] + "01" <= day <= today
                    and str(gift.get("signStatus")) == "1" and str(gift.get("giftStatus")) == "0"):
                label = f"签到礼包 {day}"
                record_chronicle_receipt(summary, label, step(label, pc.claim_sign, day))

    basic = step("复查已解锁等级礼包", pc.call, "GET", "/peak/list/basic")
    if isinstance(basic, dict):
        for mold, gift in _ready_basic(basic, paired):
            kind = "搭档礼包" if mold == "2" else "等级礼包"
            label = f"{kind} {gift.get('giftName') or gift['sLbCode']}"
            record_chronicle_receipt(summary, label, step(label, _send_basic, pc.call, gift, mold))

    tasks = step("刷新每日任务详情", daily.merged_tasks)
    if isinstance(tasks, list) and all(isinstance(task, dict) for task in tasks):
        summary["tasks"] = normalize_tasks(tasks)
        summary["tasks_updated_at"] = beijing_now().strftime("%Y-%m-%d %H:%M:%S")
    refresh_assets()


def _monthly_data(call, path, expected):
    try:
        reply = call("POST", path)
        if isinstance(reply, dict):
            ensure_success(reply)
    except AssistantAuthError:
        raise
    except ActivityError as error:
        raise ActivityError("累签请求未成功，请在助手核对", error.code) from error
    if (not isinstance(reply, dict) or str(reply.get("returnCode")) != "0" or str(reply.get("result")) != "0"
            or not isinstance(reply.get("data"), expected) or _receipt_conflict(reply)):
        raise ActivityError("累签结果未确认，请在助手核对")
    return reply["data"]


def _monthly_progress(data, today):
    days = str(data.get("signInDays"))
    rewards = data.get("signRewards")
    if not days.isdecimal() or int(days) > today.day or not isinstance(rewards, list) or not rewards:
        raise ActivityError("本月签到进度不明，已跳过领取")
    last_day = monthrange(today.year, today.month)[1]
    tiers = {}
    for row in rewards:
        if not isinstance(row, dict):
            raise ActivityError("累签奖励档位不明，已跳过领取")
        kind, name = str(row.get("iDayType")), row.get("sAvatarName")
        threshold = str(last_day if kind == "2" else row.get("iDays"))
        if (kind not in ("1", "2") or not threshold.isdecimal() or not 1 <= int(threshold) <= last_day
                or not isinstance(name, str) or not re.fullmatch(r"[\w· -]{1,48}", name)
                or not name.strip() or name in tiers):
            raise ActivityError("累签奖励档位不明，已跳过领取")
        tiers[name] = int(threshold)
    return int(days), sorted(name for name, threshold in tiers.items() if int(days) >= threshold)


def _monthly_state(path, month, user_id):
    identity = {"month": month, "user_id": str(user_id)}
    try:
        state = read_json(path)
    except FileNotFoundError:
        return identity
    except ValueError as error:
        raise ActivityError("本月累签记录异常，请在助手核对") from error
    if (not isinstance(state, dict) or not isinstance(state.get("received", []), list)
            or any(not isinstance(name, str) for name in state.get("received", []))):
        raise ActivityError("本月累签记录异常，请在助手核对")
    return state if all(state.get(k) == v for k, v in identity.items()) else identity


def run_chronicle_monthly(summary, check_only):
    """按当月配置领取头像框。进度不包含领取状态，只记录发奖回执中的名称。"""
    import peak_client as pc

    if summary.get("auth_expired") or summary.get("rate_limited"):
        return

    def collect():
        today = beijing_now().date()
        progress = _monthly_data(pc.call, "/yoyo/getgradesignindays", dict)
        days, eligible = _monthly_progress(progress, today)
        prefix = f"已签 {days} 天"
        if check_only or not eligible:
            return prefix + (f" · 达标 {len(eligible)} 档" if eligible else " · 未达标")

        path = account_directory() / MONTHLY_STATUS_FILE
        state = _monthly_state(path, today.strftime("%Y-%m"), pc.SESSION["userId"])
        received = set(state.get("received", ()))
        if received.issuperset(eligible):
            return prefix + " · 已领取"
        if state.get("attempted") == today.isoformat() and state.get("tiers") == eligible:
            return prefix + " · 今日已提交"
        if beijing_now().date() != today:
            raise ActivityError("北京时间已跨天，请重新核对累签进度")
        # 领取没有逐档参数。先记下本次档位，响应丢失时当天不重发，新增档位仍可领取。
        state.update(attempted=today.isoformat(), tiers=eligible)
        write_json(path, state, secret=True)
        try:
            rewards = _monthly_data(pc.call, "/yoyo/dnf/signcumulativereward", list)
        except AssistantAuthError:
            # 明确拒绝登录时没有发奖，更新授权后允许当天继续。
            state.pop("attempted")
            write_json(path, state, secret=True)
            raise
        if not rewards:
            return prefix + " · 无新增奖励"
        names = set()
        for reward in rewards:
            name = reward.get("sAvatarName") if isinstance(reward, dict) else None
            if name not in eligible or _receipt_conflict(reward):
                raise ActivityError("头像框回执与本月档位不符，请在助手核对")
            names.add(name)
        new = sorted(names - received)
        if not new:
            return prefix + " · 无新增奖励"
        summary.setdefault("receipts", []).extend(f"{MONTHLY_LABEL} · {name}" for name in new)
        state["received"] = sorted(received | names)
        write_json(path, state, secret=True)
        return prefix + f" · 新领 {len(new)} 个"

    status = run_step(summary, MONTHLY_LABEL, collect, quiet_success=True)
    if status:
        summary["actions"][-1]["result"] = status
        print(f"[{MONTHLY_LABEL}] {status}", flush=True)


def run_chronicle_extras(summary, check_only):
    import peak_client as pc
    import daily

    def call(method, path, extra=None):
        return ensure_success(pc.call(method, path, extra))

    seen = set()
    for app_view, query in ((False, daily.task_snapshot), (True, daily.task_snapshot_app)):
        tasks = run_step(summary, "查询搭档任务（App）" if app_view else "查询搭档任务（H5）", query)
        for task in tasks or []:
            identifier = str(task.get("pActionId") or "")
            if not identifier or identifier in seen:
                continue
            seen.add(identifier)
            if int(task.get("pStatus", -1)) == 2 and not check_only:
                label = f"搭档任务 {task.get('name') or identifier}"
                result = run_step(summary, label, lambda: ensure_success(pc.claim_task(identifier))
                                  if app_view else call("POST", "/yoyo/dnf/doactionincrexp", {"actionId": identifier}))
                record_chronicle_receipt(summary, label, result, task=True)

    signs = run_step(summary, "查询连续签到奖励", lambda: call("GET", "/peak/list/sign"))
    if signs and not check_only:
        for gift in signs.get("gifts", []):
            if int(gift.get("status", -1)) == 0:
                label = f"连续签到奖励 {gift.get('date', '')}"
                result = run_step(summary, label, lambda: ensure_success(pc.claim_sign(gift["date"])))
                record_chronicle_receipt(summary, label, result)
    basic = run_step(summary, "查询搭档等级礼包", lambda: call("GET", "/peak/list/basic"))
    if basic and not check_only:
        for mold, gift in _ready_basic(basic, paired=True):
            if mold == "2":
                label = f"搭档礼包 {gift.get('giftName') or gift['sLbCode']}"
                result = run_step(summary, label, lambda: _send_basic(call, gift, mold))
                record_chronicle_receipt(summary, label, result)

    run_chronicle_monthly(summary, check_only)
