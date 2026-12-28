"""使用当前 QQ 的助手主角色首次绑定官网活动，不改动已绑定活动。"""
import ast
import json
import re
from time import time_ns
from urllib.parse import quote, unquote

from activity_http import ActivityError, WebAuthError, has_web_grant, parse_cookie, web_cookie_header

AMS_TARGET_APPID = "1107991855"


def read_binding(data, uin):
    """明确空绑定才能提交。异常或部分字段缺失时禁止覆盖。"""
    if not isinstance(data, dict):
        raise ActivityError("无法确认官网绑定状态")
    role = data.get("bindarea", data.get("data", data))
    if role is None or role == {} or role == [] or role == "":
        if "bindarea" in data or "data" in data:
            return None
        raise ActivityError("官网未返回角色状态")
    if not isinstance(role, dict):
        raise ActivityError("官网绑定格式已变化")
    if role.get("Fuin") and str(role["Fuin"]).lstrip("o0") != str(uin).lstrip("o0"):
        raise ActivityError("官网角色所属 QQ 与当前账户不一致")
    area = role.get("Farea") or role.get("FPartition") or role.get("sArea") or role.get("area")
    identifier = role.get("FroleId") or role.get("sRoleId") or role.get("roleId")
    if str(area) in ("0", "None", "") and not identifier and "Farea" in role and not role.get("FroleName"):
        return None
    if not area or not identifier or str(area) == "0" or str(identifier) == "0":
        raise ActivityError("官网绑定信息不完整，本次保留原绑定")
    return str(area), str(identifier)


def role_response(text):
    """兼容官网 JSON、JSONP 及旧版对象字面量，不执行返回的脚本。"""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start or len(text) > 262144:
        raise ActivityError("官网角色列表无效")
    body = text[start:end + 1]
    try:
        data = json.loads(body)
    except ValueError:
        body = re.sub(r'([,{]\s*)([a-zA-Z_]\w*)\s*:', r'\1"\2":', body)
        try:
            data = ast.literal_eval(body)
        except (ValueError, SyntaxError, RecursionError) as error:
            raise ActivityError("无法读取官网角色列表") from error
    if not isinstance(data, dict):
        raise ActivityError("无法读取官网角色列表")
    if str(data.get("retCode")) == "-1019":
        raise WebAuthError("官网授权已失效，请重新扫码")
    if str(data.get("retCode")) != "0":
        raise ActivityError("官网暂时无法查询角色")
    return data


def default_role(http, session, cookie):
    """只查询助手主角色所在区服，区服号使用 serverId，角色号使用 originalRoleId。"""
    if session.get("roleConfirmed") is False:
        raise ActivityError("助手主角色不明确，请右键账户选择“角色管理”并确认首选角色")
    area = str(session.get("sPartition", ""))
    identifier = str(session.get("sRoleId", ""))
    if not all(re.fullmatch(r"[1-9]\d*", value) for value in (area, identifier)):
        raise ActivityError("助手没有返回完整角色，请更新助手登录")
    params = {"game": "dnf", "area": area, "sCloudApiName": "ams.gameattr.role",
              "callback": str(time_ns() // 1000000)}
    values = parse_cookie(cookie)
    if has_web_grant(values) and values.get("access_token"):
        params.update({"needGopenid": "1", "isPreengage": "1", "sAMSTrusteeship": "1",
                       "sAMSAcctype": "qq", "sAMSAccessToken": values["access_token"],
                       "sAMSAppOpenId": values["openid"], "sAMSTargetAppId": AMS_TARGET_APPID,
                       "sAMSSourceAppId": values.get("appid", ""), "openid": "<sAMSGameOpenId>",
                       "iUin": "<sAMSGameOpenId>", "uin": "<sAMSGameOpenId>"})
    response = http.request("GET", "https://comm.aci.game.qq.com/main", params=params,
                            headers={"Cookie": web_cookie_header(cookie, values),
                                     "Referer": "https://dnf.qq.com/"})
    if response.is_redirect:
        raise WebAuthError("官网授权已失效，请重新扫码")
    data = role_response(response.text)
    fields = dict(part.split("=", 1) for part in str(data.get("data", "")).split("&") if "=" in part)
    if fields.get("result", "0") != "0":
        raise ActivityError("官网角色查询未成功，请稍后重试")
    roles = fields.get("msg") or fields.get("_webplat_msg", "")
    matches = []
    for row in roles.split("|"):
        parts = row.split()
        if len(parts) >= 2 and parts[0] == identifier:
            matches.append(unquote(parts[1]))
    if len(matches) != 1 or not matches[0]:
        raise ActivityError("该大区未匹配到助手角色，已跳过自动绑定")
    if session.get("roleName") and session["roleName"] != matches[0]:
        raise ActivityError("官网角色名与助手不一致，请更新助手登录")
    if not data.get("checkparam") or not data.get("md5str"):
        raise ActivityError("官网角色校验未完成，请稍后重试")
    return {"sArea": area, "sPartition": area, "sRoleId": identifier,
            "sAreaName": quote(session.get("serverName") or area, safe=""),
            "sRoleName": quote(matches[0], safe=""),
            "sCheckparam": data["checkparam"], "sMd5str": data["md5str"],
            "ams_checkparam": data["checkparam"], "ams_md5str": data["md5str"]}
