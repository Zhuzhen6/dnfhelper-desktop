"""道聚城签到、已达标任务与用户单独确认的聚豆兑换。"""
import calendar
import hashlib
import re
import time
from urllib.parse import unquote

import requests

from activity_benefits import AUTH_ERRORS, check_result
from activity_binding import default_role
from activity_catalog import ACTIVITIES, beijing_now
from activity_http import ActivityError, parse_json, require_cookie_identity, run_step
from qq_connect import compute_gtk


CATALOG = "https://app.daoju.qq.com/jd/js/dnf_index_list_dj_info_json.js"
BALANCE = "https://apps.game.qq.com/daoju/swoole/api/query_cloud_ticket"
EXCHANGE = "https://apps.game.qq.com/daoju/igw/main/"
SIGN = "https://comm.ams.game.qq.com/ams/ame/amesvr"
TASKS = "https://djcapp.game.qq.com/daoju/v3/api/we/usertaskv2/Usertask.php"
MILESTONES = ((3, "322021"), (7, "322036"), (10, "322037"), (15, "322038"),
              (20, "322039"), (25, "322040"))
DAILY = {"100066": "礼包达人", "100040": "绝不错亿", "302124": "有理想", "327091": "兑换有礼"}
CHESTS = {"100001": "活跃度银宝箱", "100002": "活跃度金宝箱"}
AUTH_HINT = "请在“补齐授权”→“单独更新”→“道聚城签到与兑换”中，用同一 QQ 完成道聚城授权"
SIGN_HINT = "请在掌上道聚城查看今日签到记录，若未签到请在 App 完成，之后单独执行道聚城领取奖励"


class SignBusy(ActivityError):
    """签到提交结果不明。只允许复查状态，不重复提交。"""


def daoju_choices(http):
    """仅列出 DNF 纯聚豆商品，排除换购、抽奖、App 专享和过期商品。"""
    result = http.json("GET", CATALOG)
    data = result.get("data")
    if str(result.get("status")) != "0" or not isinstance(data, dict) or not isinstance(data.get("list"), dict):
        raise ActivityError("道聚城商品目录暂时不可用，请稍后重试")
    now = beijing_now().strftime("%Y-%m-%d %H:%M:%S")
    choices = {}
    required = {"sBizCode": "dnf", "iType": "26", "iActionId": "2594", "iPlugId": "9800",
                "judou_type": "dh", "iPubStatus": "1", "iStatus": "1", "iJfPrice": "0"}
    for row in data["list"].values():
        if not isinstance(row, dict) or any(str(row.get(k)) != v for k, v in required.items()):
            continue
        if row.get("sAppName") or not row.get("dtBeginTime") or not row.get("dtEndTime"):
            continue
        if not str(row["dtBeginTime"]) <= now <= str(row["dtEndTime"]):
            continue
        number, price = str(row.get("iGoodsId")), str(row.get("iPrice"))
        name = row.get("sGoodsName")
        if not isinstance(name, str) or not name or not all(re.fullmatch(r"[1-9]\d{0,9}", n) for n in (number, price)):
            continue
        tag = hashlib.sha256(name.encode()).hexdigest()[:12]
        choices[f"{number}:{price}:{tag}"] = f"{name} · {price} 聚豆"
    return choices


class Daoju:
    def __init__(self, http, session, config):
        cookie = config.get("daoju_cookie") or config.get("web_cookie")
        if not cookie:
            raise ActivityError(AUTH_HINT)
        values = require_cookie_identity(cookie, session["uin"])
        if not values.get("skey") or not values.get("uin"):
            raise ActivityError(AUTH_HINT)
        self.http = http
        self.cookie = f"uin={values['uin']}; skey={values['skey']}"
        self.gtk = compute_gtk(values["skey"])

    def request(self, url, params, *, data=None, claim=False):
        headers = {"Cookie": self.cookie, "Referer": ACTIVITIES["daoju"][2],
                   "Origin": "https://daoju.qq.com", "X-Requested-With": "XMLHttpRequest"}
        try:
            reply = self.http.request("POST" if data else "GET", url, params=params, data=data, headers=headers)
        except ActivityError as error:
            if str(error).startswith(("HTTP 401", "HTTP 403")):
                raise ActivityError(AUTH_HINT, 401) from error
            if str(error).startswith("HTTP 429"):
                raise ActivityError("道聚城请求频繁，请稍后重试", 429) from error
            raise
        if reply.is_redirect:
            raise ActivityError(AUTH_HINT, 401)
        # 聚豆网页有两种 JS 变量赋值响应。仅解析 JSON，禁止运行返回的脚本。
        text = re.sub(r"^\s*(?:var\s+)?(?:jsonp|i_buy)\s*=\s*", "", reply.text).strip().rstrip(";")
        result = parse_json(text)
        try:
            if not check_result(result):
                raise ActivityError("道聚城未返回明确结果，请在官方页面核实")
        except ActivityError as error:
            if error.code in AUTH_ERRORS or "no g_tk" in str(error):
                raise ActivityError(AUTH_HINT, 401) from error
            if error.code == "429":
                raise ActivityError("道聚城请求频繁，请稍后重试", 429) from error
            if "人数过多" in str(error):
                if data and data.get("iFlowId") == "96939":
                    raise SignBusy("道聚城提示访问人数过多", 429) from error
                raise ActivityError("道聚城提示人数过多，请稍后重试或在掌上道聚城完成", 429) from error
            if error.code in {"190001", "99999", "-9999"} or any(word in str(error) for word in ("频繁", "限流")):
                raise ActivityError("道聚城请求频繁，请稍后重试", 429) from error
            if claim and any(word in str(error) for word in ("已领", "已签到", "已经签到", "已经领", "重复领取")):
                print("该项已处理，跳过重复领取", flush=True)
                return None
            if not error.code:
                raise
            code = error.code if re.fullmatch(r"-?\d{1,9}", error.code) else "未知"
            raise ActivityError(f"道聚城返回 {code}，请在掌上道聚城核对参与资格", code) from error
        return result

    def balance(self):
        result = self.request(BALANCE, {"c": "Querycloudticket", "a": "query_protal", "acctid": "A100078",
                                        "id": "28", "_output_format": "jsonp"})
        balance = result.get("balance")
        if not isinstance(balance, dict) or not str(balance.get("28")).isdecimal():
            raise ActivityError("道聚城未确认可用聚豆余额")
        return int(balance["28"])

    def sign(self, flow):
        base = {"sServiceType": "djc", "iActivityId": "11117", "isXhrPost": "true"}
        params = {**base, "ameVersion": "0.3", "sServiceDepartment": "group_k", "sSDID": ""}
        data = {**base, "iFlowId": flow, "xhr": "1", "g_tk": self.gtk,
                "month": beijing_now().strftime("%Y%m"), "xhrPostKey": f"xhr_{int(time.time() * 1000)}"}
        return self.request(SIGN, params, data=data, claim=flow not in ("321961", "153729"))

    def today(self):
        # 官网 judou2.0/js/SignIn2.js 的 153729 返回今日签到和赠豆领取两个独立标记。
        result = self.sign("153729")
        for block in (result.get("flowRet"), result.get("modRet"), result):
            if not isinstance(block, dict) or "sOutValue1" not in block:
                continue
            signed, claimed = str(block["sOutValue1"]), str(block.get("sOutValue2"))
            if signed in {"0", "1"} and re.fullmatch(r"\d{1,6}", claimed, re.ASCII):
                if signed == "0" and int(claimed):
                    break
                return signed == "1", int(claimed) > 0
        raise ActivityError(f"未确认今日签到或赠豆状态，{SIGN_HINT}")

    def sign_once(self):
        today = beijing_now().date()
        reason = ""
        try:
            self.sign("96939")
        except SignBusy as error:
            reason = str(error)
        except requests.RequestException:
            reason = "签到请求未收到响应"
        if reason:
            print(f"{reason}，只读复查一次。", flush=True)
        try:
            signed, claimed = self.today()
        except (ActivityError, requests.RequestException, ValueError) as error:
            if isinstance(error, ActivityError) and error.code in {"401", "429"}:
                raise
            raise ActivityError(f"签到后查询失败，{SIGN_HINT}") from error
        if beijing_now().date() != today:
            raise ActivityError(f"签到期间已跨日，{SIGN_HINT}")
        if not signed:
            raise ActivityError(f"{reason or '提交后官网仍显示未签到'}，{SIGN_HINT}")
        print("官网已确认今日签到。", flush=True)
        return signed, claimed

    def signed_days(self):
        result = self.sign("321961")
        module = result.get("modRet")
        data = module.get("jData") if isinstance(module, dict) else None
        if not isinstance(data, dict) or not str(data.get("monthNum")).isdecimal():
            raise ActivityError("未确认本月签到天数，请在掌上道聚城查看累计奖励")
        count = int(data["monthNum"])
        now = beijing_now()
        if count > now.day:
            raise ActivityError("道聚城返回的签到天数异常，请稍后重试")
        print(f"本月已签到 {count} 天", flush=True)
        return count

    def task(self, task_id=None):
        params = {"optype": "get_usertask_list", "output_format": "json", "_output_fmt": "json",
                  "iAppId": "1001", "_app_id": "1001", "appid": "1001"}
        if task_id:
            params.update(optype="receive_usertask", iruleId=task_id)
        return self.request(TASKS, params, claim=bool(task_id))

    def available_tasks(self, recovery=False):
        data = self.task().get("data")
        if not isinstance(data, dict) or not isinstance(data.get("list"), dict):
            raise ActivityError("未获取任务，请在掌上道聚城查看每日任务和活跃度宝箱")
        day, chests = data["list"].get("day"), data.get("chest_list")
        if not isinstance(day, list) or not isinstance(chests, (dict, list)):
            raise ActivityError("道聚城任务列表格式已变化，请在掌上道聚城核实")
        rows = day + (list(chests.values()) if isinstance(chests, dict) else chests)
        allowed = DAILY.keys() | CHESTS.keys()
        self.has_unfinished_tasks = False
        ready = set()
        for row in rows:
            if not isinstance(row, dict) or str(row.get("iruleId")) not in allowed:
                continue
            state = str(row.get("iStatus", ""))
            if state == "0" and "已领" not in str(row.get("sBtnDesc")):
                self.has_unfinished_tasks = True
            if state == "2" or "已领" in str(row.get("sBtnDesc")) or (recovery and state != "1"):
                continue
            current, needed = str(row.get("iCurrentNum")), str(row.get("iCompleteNum"))
            if current.isdecimal() and needed.isdecimal() and int(current) < int(needed):
                self.has_unfinished_tasks = True
            if current.isdecimal() and needed.isdecimal() and int(current) >= int(needed) > 0:
                ready.add(str(row["iruleId"]))
        return ready


def daoju_balance(http, session, config):
    return Daoju(http, session, config).balance()


def exchange_daoju(http, session, config, item, *, reserve=0, before_submit=None):
    """按用户选定的商品、价格和助手主角色兑换一次，结果不明时不自动重试。"""
    client = Daoju(http, session, config)
    role = default_role(http, session, client.cookie)
    balance = client.balance()
    choices = daoju_choices(http)
    if item not in choices:
        raise ActivityError("聚豆商品已下架或价格已变化，请重新选择")
    number, price, _ = item.split(":")
    if type(reserve) is not int or reserve < 0 or balance < int(price) + reserve:
        raise ActivityError(f"当前仅有 {balance} 聚豆，不足以兑换所选商品")
    params = {"_service": "buy.plug.php.judou", "_app_id": "1003", "_plug_id": "9800", "_from": "pc",
              "_biz_code": "dnf", "_jsvar": "i_buy", "buynum": "1", "tradeType": "2", "channel": "1",
              "iActionType": "26", "iActionId": "2594", "propid": number, "iGoodsSeqId": number,
              "areaid": role["sArea"], "iZone": role["sArea"], "lRoleId": role["sRoleId"],
              "roleid": role["sRoleId"], "rolename": unquote(role["sRoleName"]), "p_tk": client.gtk}
    if before_submit:
        before_submit()
    try:
        result = client.request(EXCHANGE, params)
    except (requests.RequestException, ActivityError, ValueError) as error:
        if isinstance(error, ActivityError) and error.code:
            raise
        raise ActivityError("兑换结果未确认，请先核对聚豆兑换记录，勿重复提交") from error
    if str(result.get("ret")) != "0" or not result.get("serial"):
        raise ActivityError("未收到兑换订单号，请先核对聚豆兑换记录，勿重复提交")
    return choices[item]


def run_daoju_recovery(http, session, config, summary):
    """仅领取官网明确显示已达标、尚未领取的奖励。"""
    run_daoju(http, session, config, summary, False, recovery=True)


def _received(result):
    if not isinstance(result, dict):
        return False
    # 部分活动的外层网关返回成功，业务消息仍提示已经领取。
    message = " ".join(str(result.get(key, "")) for key in
                       ("msg", "sMsg", "message", "errmsg", "returnMsg", "flowRet", "modRet", "data", "jData"))
    if any(word in message for word in ("已领", "已经领", "重复", "未达", "未满足", "失败", "暂无", "不足", "频繁")):
        return False
    try:
        return check_result(result)
    except ActivityError:
        return False


def run_daoju(http, session, config, summary, check_only, *, recovery=False):
    client = Daoju(http, session, config)
    stopped = False

    def step(title, callback, *args):
        def execute():
            nonlocal stopped
            try:
                return callback(*args)
            except ActivityError as error:
                if error.code in {"401", "429"}:
                    stopped = True
                raise
        if not stopped:
            return run_step(summary, title, execute)

    def claim(title, callback, key):
        if _received(step(title, callback, key)):
            summary.setdefault("receipts", []).append(title)

    status = step("查询今日签到与聚豆奖励", client.today)
    if status == (False, False) and not check_only and not recovery:
        status = step("每日聚豆签到", client.sign_once)
    if status is not None:
        signed, claimed = status
        daily = "今日已签到，赠豆已领" if claimed else "今日已签到，赠豆未领"
        print(daily if signed else "今日尚未签到", flush=True)
        if signed and not claimed and not check_only:
            claim("领取签到赠送聚豆", client.sign, "324410")
    # 官网只提供累计天数，无法据此区分已领与未领，复查不再提交。
    days = None if recovery else step("查询本月签到天数", client.signed_days)
    if days and not check_only:
        now = beijing_now()
        for required, flow in MILESTONES:
            if days >= required:
                claim(f"累计签到 {required} 天", client.sign, flow)
        if days == calendar.monthrange(now.year, now.month)[1]:
            claim("签到全勤奖", client.sign, "881740")

    ready = step("查询每日任务和活跃度宝箱", client.available_tasks, recovery)
    if ready is not None:
        print(f"道聚城已达标任务及宝箱共 {len(ready)} 项", flush=True)
        if not check_only:
            for key, title in DAILY.items():
                if key in ready:
                    claim(title, client.task, key)
            if ready & DAILY.keys():
                ready = step("回查活跃度宝箱", client.available_tasks, recovery) or set()
            for key, title in CHESTS.items():
                if key in ready:
                    claim(title, client.task, key)
            if client.has_unfinished_tasks:
                summary["needs_recovery"] = True
    balance = step("查询可用聚豆", client.balance)
    if balance is not None:
        summary["daoju_balance"] = balance
        summary.setdefault("assets", {})["daoju"] = balance
        print(f"当前可用聚豆 {balance} 个", flush=True)
