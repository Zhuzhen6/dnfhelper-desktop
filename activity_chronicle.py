"""编年史搭档绑定、任务与等级奖励。"""
import re

from activity_catalog import beijing_now
from activity_http import ActivityError, ensure_success, run_step
from desktop_storage import read_json, write_json


PARTNER_STATUS_FILE = "chronicle_partner.json"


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


def save_partner_status(directory, session, month, paired):
    write_json(directory / PARTNER_STATUS_FILE,
               {"month": month, "user_id": str(session["userId"]), "paired": paired}, secret=True)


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
    data = call("POST", "/yoyo/dnf/getusertasklist", session=session).get("data")
    if not isinstance(data, dict):
        raise ActivityError("无法确认当前搭档状态")
    partner_id = str(data.get("pUserId") or "").strip()
    has_partner = str(data.get("hasPartner")).lower()
    if has_partner in ("true", "1") and partner_id not in ("", "0"):
        return partner_id
    if has_partner in ("false", "0") and partner_id in ("", "0"):
        return ""
    raise ActivityError("无法确认当前搭档状态")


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
        month = beijing_now().strftime("%Y-%m")
        save_partner_status(first_dir, first_session, month, None)
        save_partner_status(account_dir, session, month, None)
        # 响应丢失时，双方复查结果仍可确认服务端已经完成绑定。
        attempt = {"actions": [], "pending": []}
        run_step(attempt, f"提交绑定 {label}", lambda: call(
            "POST", "/yoyo/dnf/bindUserPartner", {"pUserId": user_id, "isBind": "1"},
            session=first_session), quiet_success=True)
        first_partner = run_step(summary, f"复查 {first_name} 的搭档",
                                 lambda: refresh_partner_status(first_dir, call, first_session), quiet_success=True)
        second_partner = run_step(summary, f"复查 {name} 的搭档",
                                  lambda: refresh_partner_status(account_dir, call, session), quiet_success=True)
        if first_partner == user_id and second_partner == str(first_session["userId"]):
            paired += 1
            print(f"{label}：绑定成功", flush=True)
        else:
            summary["pending"].extend(attempt["pending"])
            message = f"{label}：未能确认双方绑定，请稍后重新配对或在编年史页面查看"
            summary["pending"].append(message)
            print(message, flush=True)

    if waiting is not None:
        print(f"{waiting[0]}：本次落单，保留单人状态", flush=True)
    print(f"本机搭档配对结束，成功 {paired} 对", flush=True)
    return 1 if summary["pending"] else 0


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
                run_step(summary, f"搭档任务 {task.get('name', identifier)}",
                         lambda identifier=identifier, app_view=app_view: ensure_success(pc.claim_task(identifier))
                         if app_view else call("POST", "/yoyo/dnf/doactionincrexp", {"actionId": identifier}))

    signs = run_step(summary, "查询连续签到奖励", lambda: call("GET", "/peak/list/sign"))
    if signs and not check_only:
        for gift in signs.get("gifts", []):
            if int(gift.get("status", -1)) == 0:
                run_step(summary, f"连续签到奖励 {gift.get('date', '')}",
                         lambda gift=gift: ensure_success(pc.claim_sign(gift["date"])))
    basic = run_step(summary, "查询搭档等级礼包", lambda: call("GET", "/peak/list/basic"))
    if basic and basic.get("hasPartner") and not check_only:
        for gift in basic.get("basic2List", []):
            if int(gift.get("isLock", 1)) == 0 and int(gift.get("isUsed", 1)) == 0:
                run_step(summary, f"搭档礼包 {gift.get('giftName', '')}", lambda gift=gift: call(
                    "GET", "/peak/send/basic", {"isLock": "0", "amsid": gift["sLbCode"],
                     "iLbSel1": gift["iLbSel1"], "num": "1", "mold": "2"}))
