"""神迹、心悦与道聚城。仅执行目录内的固定领奖步骤。"""
import json
from urllib.parse import urlsplit

from activity_catalog import available_activities
from activity_http import ActivityError, parse_json, require_cookie_identity, run_step
from qq_connect import QQ_CONNECT_APPID
from webview_dual import APP_ID


AUTH_ERRORS = {"101", "102", "401", "100001", "100002", "-100001", "400001"}
CEIBA = {"gbot26": ("gbot", "30404"), "xinyue": ("tgclub", "15488")}
STEPS = {
    "gbot26": (("神迹冒险家礼包 1", "506461"), ("神迹冒险家礼包 2", "506464"),
               ("神迹任务奖励 1", "506645"), ("神迹任务奖励 2", "506646")),
    "xinyue": (("查询会员等级与周月礼包资格", "131053"), ("核定角色与荣耀镖局队伍", "131111"),
               ("每日礼包", "130233"), ("返利勇士币", "131143"),
               ("高级运镖", "131323"), ("中级运镖", "131322"), ("初级运镖", "131305"),
               ("队伍三次运镖加成", "131432"), ("查询成就点", "131049"),
               ("查询勇士币", "131050"), ("查询抽奖券", "131051")),
    "daoju": (("每日聚豆签到", "96939"), ("领取签到赠送聚豆", "324410"),
              ("累计签到与全勤奖", "321961"), ("每日任务与活跃度宝箱", "tasks"), ("查询可用聚豆", "balance")),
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


def ceiba_identity(cookie, session):
    if not cookie:
        raise ActivityError("请先完成官网授权")
    values = require_cookie_identity(cookie, session["uin"])
    if (values.get("acctype") != "qc" or not values.get("openid") or not values.get("access_token")
            or values.get("appid") not in (QQ_CONNECT_APPID, APP_ID)):
        raise ActivityError("此活动需 QQ 互联授权，请使用 QQ 扫码登录，或打开官方页面领取")
    return values


def ceiba_request(http, key, values, flow, *, role=None, min_interval=2, team_arg=None):
    activity = available_activities().get(key)
    if not activity:
        raise ActivityError("活动已结束")
    url = activity[2]
    headers = {"Referer": url, "Origin": "https://" + urlsplit(url).netloc,
               "T-MODE": "true", "T-ACCOUNT-TYPE": "qc", "T-APPID": values["appid"],
               "T-OPENID": values["openid"], "T-ACCESS-TOKEN": values["access_token"]}
    if flow in ("GetBindRole", "BindRole"):
        body = {"game_code": "dnf", "device": "pc", "scene": "ceiba"}
        if flow == "BindRole":
            if key != "xinyue" or not role:
                raise ActivityError("心悦绑定角色不完整")
            body["role"] = role
        reply = http.request("POST", "https://agw.xinyue.qq.com/amp2.RoleSrv/" + flow,
                             headers=headers, json=body)
    else:
        business, activity_id = CEIBA[key]
        data = {"ceiba_plat_id": "android"}
        body = {"biz_id": business, "act_id": activity_id, "flow_id": flow}
        if role:
            body["role"] = role
            data.update(pNum=1, cExtData={})
        if team_arg is not None:
            field = {"131103": "team_name", "131114": "teamCode", "131113": "invitationCode"}.get(flow)
            if key != "xinyue" or not role or not field or not isinstance(team_arg, str) or not team_arg:
                raise ActivityError("心悦组队参数无效")
            data[field] = team_arg
        body["data"] = json.dumps(data)
        reply = http.request("POST", "https://agw.xinyue.qq.com/amp2.WPESrv/WPEIndex", headers=headers,
                             params={"actId": activity_id, "flowId": flow}, json=body, min_interval=min_interval)
    if reply.is_redirect:
        raise ActivityError("活动要求重新登录，请在官方页面核实", 401)
    result = parse_json(reply.text)
    if flow == "GetBindRole" and str(result.get("ret")) == "300015" and result.get("roles") == []:
        return result
    if not check_result(result):
        raise ActivityError("活动未返回明确结果，请打开官方页面核实")
    return result


def run_benefits(http, key, session, config, summary, check_only, *, directory=None):
    if key == "xinyue":
        from activity_xinyue import run_xinyue
        return run_xinyue(http, session, config, summary, check_only, directory=directory)
    if key == "daoju":
        from activity_daoju import run_daoju
        return run_daoju(http, session, config, summary, check_only)
    values = ceiba_identity(config["web_cookie"], session)
    if check_only:
        return

    def claim(title, flow):
        try:
            reply = ceiba_request(http, key, values, flow)
            data = reply.get("data")
            if isinstance(data, str) and data.lstrip().startswith("{"):
                data = parse_json(data)
            message = str(reply)
            if any(word in message for word in ("已领取", "已经领取")):
                return True
            if (isinstance(data, dict) and str(data.get("iRet")) in ("0", "200") and
                    not any(word in message for word in ("重复", "失败", "未达", "未满足", "已领"))):
                summary.setdefault("receipts", []).append(title)
                return True
            return False
        except ActivityError as error:
            if error.code in AUTH_ERRORS or "no g_tk" in str(error):
                # 此处只终止当前活动，保留官网和助手的授权状态。
                hint = "请在活动的官方页面确认授权"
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

    confirmed = 0
    for title, flow in STEPS[key]:
        result = run_step(summary, title, lambda: claim(title, flow))
        if result is None:
            break
        confirmed += int(result)
    if confirmed == len(STEPS[key]):
        summary.setdefault("completed_rewards", {})[key] = True
