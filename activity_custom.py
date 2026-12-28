"""按自定义规则执行活动步骤。凭证始终来自账户授权，规则本身不含任何凭证。"""
import json
import time
from urllib.parse import quote, urlsplit

from activity_benefits import AUTH_ERRORS, check_result
from activity_catalog import custom_activity_catalog
from activity_http import (ActivityError, WebAuthError, ensure_success, has_web_grant,
                           parse_json, require_cookie_identity, run_step)
from qq_connect import compute_gtk


def _step_scope(step):
    """道聚城 AMS 流程使用独立的 skey 授权，其余步骤使用官网授权。"""
    if step["kind"] == "ams" and step["serviceType"] == "djc":
        return "daoju"
    return "web"


def required_scopes(rule):
    return tuple(dict.fromkeys(_step_scope(step) for step in rule["steps"] if step.get("enabled", True)))


def _origin(url):
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _form_headers(referer):
    return {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest", "Referer": referer, "Origin": _origin(referer)}


class CustomActivity:
    def __init__(self, http, rule, session, config, summary):
        self.http, self.rule = http, rule
        self.session, self.config, self.summary = session, config, summary
        self.url = rule["url"]
        self.identity_checked = set()

    def cookie_for(self, scope):
        if scope == "daoju":
            cookie = self.config.get("daoju_cookie") or ""
            if not cookie:
                raise ActivityError("请点击“补齐授权”完成道聚城授权")
            values = require_cookie_identity(cookie, self.session["uin"])
            if not values.get("uin") or not values.get("skey"):
                raise ActivityError("请点击“补齐授权”，用同一 QQ 完成道聚城授权")
            return cookie, values
        cookie = self.config.get("web_cookie") or ""
        if not cookie:
            raise ActivityError("请先完成官网授权")
        values = require_cookie_identity(cookie, self.session["uin"])
        if not has_web_grant(values):
            raise ActivityError("官网未授予网页访问权限，请重新扫码授权")
        return cookie, values

    def referer(self, step):
        return step.get("referer") or self.url

    def execute(self, step):
        kind = step["kind"]
        if kind == "ams":
            return self.ams(step)
        if kind == "ide":
            return self.ide(step)
        if kind == "ceiba":
            return self.ceiba(step)
        return self.http_step(step)

    def ams(self, step):
        scope = _step_scope(step)
        cookie, values = self.cookie_for(scope)
        referer = self.referer(step)
        endpoint = step["endpoint"]
        gtk = compute_gtk(values["skey"]) if values.get("skey") else None
        query = {"ameVersion": "0.3", "sServiceType": step["serviceType"],
                 "iActivityId": step["activityId"], "sServiceDepartment": "group_k",
                 "sSDID": "", "isXhrPost": "true"}
        form = {"iActivityId": step["activityId"], "iFlowId": step["flowId"],
                "sServiceType": step["serviceType"], "xhr": "1",
                "xhrPostKey": f"xhr_{int(time.time() * 1000)}", "isXhrPost": "true"}
        if gtk is not None:
            form["g_tk"] = str(gtk)
        area = str(self.session.get("sPartition") or "")
        if area.isdigit():
            form["sArea"] = area
        form.update(step.get("extra") or {})
        headers = _form_headers(referer)
        if scope == "daoju":
            headers["Cookie"] = f"uin={values['uin']}; skey={values['skey']}"
        else:
            headers["Cookie"] = self._cookie_header(cookie, values)
        response = self.http.request("POST", endpoint, params=query, data=form, headers=headers)
        if response.is_redirect:
            raise ActivityError("活动要求重新登录，请在官方页面核实", 401)
        data = ensure_success(parse_json(response.text))
        if not check_result(data):
            raise ActivityError("活动未返回明确结果，请打开官方页面核实")
        return data

    def ide(self, step):
        cookie, values = self.cookie_for("web")
        referer = self.referer(step)
        eas_url = quote(self.url, safe="")
        payload = {"iChartId": step["chartId"], "iSubChartId": step["subChartId"],
                   "sIdeToken": step["token"], "e_code": "0", "g_code": "0",
                   "eas_url": eas_url, "eas_refer": quote(referer, safe="")}
        if values.get("access_token"):
            payload["needGopenid"] = "1"
            payload["isPreengage"] = "1"
        if values.get("skey"):
            payload["g_tk"] = str(compute_gtk(values["skey"]))
        payload.update(step.get("extra") or {})
        headers = {"Cookie": self._cookie_header(cookie, values), "Referer": referer}
        try:
            response = self.http.json("POST", step["endpoint"], data=payload, headers=headers)
        except ActivityError as error:
            if error.code == "101":
                raise WebAuthError("网页登录授权已失效，请点击“补齐授权”更新官网授权后重试", error.code) from error
            raise
        data = response.get("jData")
        if data is None and isinstance(response.get("details"), dict):
            data = response["details"].get("jData")
        if not isinstance(data, dict):
            raise ActivityError("官网未返回活动结果，请到官方页面核实")
        return ensure_success(data)

    def ceiba(self, step):
        cookie, values = self.cookie_for("web")
        referer = self.referer(step)
        headers = {"Content-Type": "application/json; charset=UTF-8", "T-MODE": "true",
                   "Referer": referer, "Origin": _origin(referer)}
        if values.get("openid") and values.get("access_token"):
            headers.update({"T-ACCOUNT-TYPE": values.get("acctype") or "qc",
                            "T-OPENID": values["openid"], "T-ACCESS-TOKEN": values["access_token"],
                            "T-APPID": values.get("appid") or ""})
        elif values.get("uin") and values.get("skey"):
            headers.update({"T-ACCOUNT-TYPE": "qq",
                            "T-OPENID": values["uin"].lstrip("o0"), "T-ACCESS-TOKEN": values["skey"],
                            "T-APPID": ""})
        else:
            raise ActivityError("缺少心悦活动登录态，请重新完成官网授权")
        inner = {"ceiba_plat_id": "android", **(step.get("extra") or {})}
        body = {"biz_id": step["bizId"], "act_id": step["actId"], "flow_id": step["flowId"],
                "data": json.dumps(inner, ensure_ascii=False)}
        response = self.http.request(
            "POST", step["endpoint"], headers=headers,
            params={"actId": step["actId"], "flowId": step["flowId"]}, json=body)
        if response.is_redirect:
            raise ActivityError("活动要求重新登录，请在官方页面核实", 401)
        data = ensure_success(parse_json(response.text))
        if not check_result(data):
            raise ActivityError("活动未返回明确结果，请打开官方页面核实")
        return data

    def http_step(self, step):
        cookie, values = self.cookie_for("web")
        referer = self.referer(step)
        headers = {"Referer": referer, "Origin": _origin(referer)}
        headers.update(step.get("headers") or {})
        headers["Cookie"] = self._cookie_header(cookie, values)
        method = step["method"]
        options = {"headers": headers}
        if method == "POST":
            body_type, body = step.get("bodyType"), step.get("body")
            if body_type == "form":
                options["data"] = body or {}
                headers.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")
            elif body_type == "json":
                options["json"] = body
                headers.setdefault("Content-Type", "application/json; charset=UTF-8")
            elif body_type == "raw":
                options["data"] = (body or "").encode("utf-8")
                headers.setdefault("Content-Type", "text/plain; charset=UTF-8")
        response = self.http.request(method, step["url"], **options)
        if response.is_redirect:
            raise ActivityError("活动要求重新登录，请在官方页面核实", 401)
        data = ensure_success(parse_json(response.text))
        if not check_result(data):
            raise ActivityError("活动未返回明确结果，请打开官方页面核实")
        return data

    @staticmethod
    def _cookie_header(cookie, values):
        from activity_http import web_cookie_header
        return web_cookie_header(cookie, values)

    def claim(self, step, secrets):
        # 前序活动或上一步执行期间可能已跨过截止时间。
        if not custom_activity_catalog(rules={self.rule["id"]: self.rule}):
            raise ActivityError("自定义活动未开始或已截止，已停止后续步骤")
        try:
            return self.execute(step)
        except ActivityError as error:
            message = str(error)
            for secret in secrets:
                if secret:
                    message = message.replace(str(secret), "[已隐藏]")
            if error.code in AUTH_ERRORS or "no g_tk" in message:
                if isinstance(error, WebAuthError):
                    raise error
                raise ActivityError("活动授权已失效或未通过，请点击“补齐授权”") from error
            if error.code in {"429", "190001", "99999", "-9999"}:
                raise ActivityError(message, error.code) from error
            if any(word in message for word in ("已领取", "已签到", "已经签到", "已经领取", "今日已")):
                print(f"[{step['name']}] 已处理，无需重复领取", flush=True)
                return True
            if error.code is None:
                raise ActivityError(f"活动返回异常，请打开官方页面核实：{message[:120]}") from error
            raise ActivityError(message, error.code) from error


def run_custom(http, rule, session, config, summary, check_only):
    activity = CustomActivity(http, rule, session, config, summary)
    cookies = {scope: activity.cookie_for(scope) for scope in required_scopes(rule)}
    if check_only:
        print("已检查自定义活动的本地授权，未发起领奖。", flush=True)
        return
    secrets = [value for _, values in cookies.values() for value in values.values()]
    for step in rule["steps"]:
        if not step.get("enabled", True):
            continue
        if summary.get("web_auth_expired"):
            break
        result = run_step(summary, step["name"], lambda current=step: activity.claim(current, secrets))
        if result is None:
            break
