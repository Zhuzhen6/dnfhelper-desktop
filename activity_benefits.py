"""神迹、心悦与道聚城。仅执行目录内的固定领奖步骤。"""
import json
import time
from urllib.parse import urlsplit

from activity_catalog import available_activities
from activity_http import ActivityError, parse_json, require_cookie_identity, run_step
from qq_connect import QQ_CONNECT_APPID, compute_gtk
from webview_dual import APP_ID


AUTH_ERRORS = {"101", "102", "401", "100001", "100002", "-100001", "400001"}
CEIBA = {"gbot26": ("gbot", "30404"), "xinyue": ("tgclub", "15488")}
STEPS = {
    "gbot26": (("神迹冒险家礼包 1", "506461"), ("神迹冒险家礼包 2", "506464"),
               ("神迹任务奖励 1", "506645"), ("神迹任务奖励 2", "506646")),
    "xinyue": (("每日礼包与成就点", "130233"), ("心悦周礼包 1", "131049"),
               ("心悦周礼包 2", "131050"), ("心悦月礼包", "131051"), ("活跃额外奖励", "131111")),
    "daoju": (("每日聚豆签到", "96939"), ("查询签到与聚豆奖励", "153729")),
}


def check_result(response):
    """网关成功仍可能包着业务错误。没有明确结果时不记为完成。"""
    confirmed = False
    for field in ("ret", "iRet", "code", "returnCode", "errcode", "status", "result"):
        code = response.get(field)
        if type(code) not in (int, str) or not str(code).lstrip("-").isdigit():
            continue
        if str(code) not in ("0", "200"):
            message = next((response[k] for k in ("sMsg", "msg", "message", "errmsg", "returnMsg")
                            if response.get(k)), "未满足领取条件")
            raise ActivityError(f"接口返回 {code}：{str(message)[:120]}", code)
        confirmed = True
    for key in ("data", "flowRet", "modRet", "jData"):
        value = response.get(key)
        if key == "data" and isinstance(value, str) and value.lstrip().startswith("{"):
            value = parse_json(value)
        if isinstance(value, dict):
            confirmed = check_result(value) or confirmed
    return confirmed


def run_benefits(http, key, session, config, summary, check_only):
    cookie = config["web_cookie"]
    if key == "daoju":
        cookie = config.get("daoju_cookie") or cookie
    if not cookie:
        raise ActivityError("请在活动配置中点击“道聚城授权”" if key == "daoju" else "请先完成官网授权")
    values = require_cookie_identity(cookie, session["uin"])
    if key == "daoju":
        if not values.get("skey") or not values.get("uin"):
            raise ActivityError("请在活动配置中点击“道聚城授权”，用同一 QQ 扫码")
    elif (values.get("acctype") != "qc" or not values.get("openid") or not values.get("access_token")
          or values.get("appid") not in (QQ_CONNECT_APPID, APP_ID)):
        raise ActivityError("此活动需 QQ 互联授权，请使用 QQ 扫码登录，或打开官方页面领取")
    if check_only:
        print("已检查本地授权类型，未发起领奖或签到。", flush=True)
        return

    def execute(flow):
        activity = available_activities().get(key)
        if not activity:
            raise ActivityError("活动已结束")
        url = activity[2]
        headers = {"Referer": url, "Origin": "https://" + urlsplit(url).netloc}
        if key == "daoju":
            base = {"sServiceType": "djc", "iActivityId": "11117", "isXhrPost": "true"}
            headers.update({"X-Requested-With": "XMLHttpRequest",
                            "Cookie": f"uin={values['uin']}; skey={values['skey']}"})
            reply = http.request("POST", "https://comm.ams.game.qq.com/ams/ame/amesvr", headers=headers,
                                 params={**base, "ameVersion": "0.3", "sServiceDepartment": "group_k", "sSDID": ""},
                                 data={**base, "iFlowId": flow, "xhr": "1", "g_tk": compute_gtk(values["skey"]),
                                       "xhrPostKey": f"xhr_{int(time.time() * 1000)}"})
        else:
            business, activity_id = CEIBA[key]
            headers.update({"T-MODE": "true", "T-ACCOUNT-TYPE": "qc", "T-APPID": values["appid"],
                            "T-OPENID": values["openid"], "T-ACCESS-TOKEN": values["access_token"]})
            reply = http.request("POST", "https://agw.xinyue.qq.com/amp2.WPESrv/WPEIndex", headers=headers,
                                 params={"actId": activity_id, "flowId": flow},
                                 json={"biz_id": business, "act_id": activity_id, "flow_id": flow,
                                       "data": json.dumps({"ceiba_plat_id": "android"})})
        if reply.is_redirect:
            raise ActivityError("活动要求重新登录，请在官方页面核实", 401)
        if not check_result(parse_json(reply.text)):
            raise ActivityError("活动未返回明确结果，请打开官方页面核实")
        return True

    def claim(title, flow):
        try:
            return execute(flow)
        except ActivityError as error:
            if error.code in AUTH_ERRORS or "no g_tk" in str(error):
                # 此处只终止当前活动，保留官网和助手的授权状态。
                hint = "请在活动配置中重新进行道聚城授权" if key == "daoju" else "请在活动的官方页面确认授权"
                raise ActivityError(hint) from error
            if error.code in {"429", "190001", "99999", "-9999"} or error.code is None:
                raise
            if any(word in str(error) for word in ("已领取", "已签到", "已经签到", "已经领取")):
                print(f"[{title}] 已处理，无需重复领取", flush=True)
                return True
            message = str(error)
            for field in ("access_token", "openid", "skey"):
                if values.get(field):
                    message = message.replace(values[field], "[已隐藏]")
            summary["pending"].append(f"{title}：{message}")
            print(f"[{title}] {message}", flush=True)
            return False

    for title, flow in STEPS[key]:
        if run_step(summary, title, lambda: claim(title, flow)) is None:
            break
