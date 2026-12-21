"""自定义活动规则：采集解析、校验、本地存储与导入导出。

规则只保存公开的流程编号和参数，绝不保存 Cookie、openid、access_token 等凭证；
执行时由程序按当前账户授权即时注入。
"""
import json
import re
import secrets
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

from activity_http import is_allowed_activity_host

BEIJING = ZoneInfo("Asia/Shanghai")
RULE_VERSION = 1
RULE_ID = re.compile(r"custom_[a-z0-9]{6,20}")
DEFAULT_ENDPOINTS = {
    "ams": "https://comm.ams.game.qq.com/ams/ame/amesvr",
    "ide": "https://comm.ams.game.qq.com/ide/",
    "ceiba": "https://agw.xinyue.qq.com/amp2.WPESrv/WPEIndex",
}
KINDS = ("ams", "ide", "ceiba", "http")

SENSITIVE_KEYS = {
    "access_token", "openid", "appid", "skey", "p_skey", "cookie", "authorization",
    "token", "gtk", "g_tk", "t-access-token", "t-openid", "xhrpostkey",
}
# 通用 HTTP 步骤只保存这些非凭证请求头，其余头运行时不回放。
ALLOWED_HEADERS = {
    "referer": "Referer", "origin": "Origin", "content-type": "Content-Type",
    "x-requested-with": "X-Requested-With", "t-mode": "T-MODE",
    "t-account-type": "T-ACCOUNT-TYPE",
}
IGNORED_AMS_KEYS = {"iActivityId", "iFlowId", "sServiceType", "g_tk", "xhr", "xhrPostKey", "isXhrPost"}
IGNORED_IDE_KEYS = {"iChartId", "iSubChartId", "sIdeToken", "g_tk", "e_code", "g_code", "eas_url", "eas_refer"}
TRACKED_HOSTS = ("apps.game.qq.com", "act.daoju.qq.com", "act.game.qq.com", "xinyue.qq.com")
STEP_KEYS = {
    "ams": {"serviceType", "activityId", "flowId", "endpoint", "referer", "extra"},
    "ide": {"chartId", "subChartId", "token", "endpoint", "referer", "extra"},
    "ceiba": {"bizId", "actId", "flowId", "endpoint", "referer", "extra"},
    "http": {"method", "url", "referer", "bodyType", "body", "headers"},
}


class RuleError(ValueError):
    """规则格式或内容无效。"""


def _as_text(value, field, *, limit=200, pattern=None, allow_empty=False):
    if not isinstance(value, str):
        raise RuleError(f"{field} 必须为字符串")
    text = value.strip()
    if not text and not allow_empty:
        raise RuleError(f"{field} 不能为空")
    if len(text) > limit or any(ch in text for ch in "\r\n\0"):
        raise RuleError(f"{field} 长度或字符无效")
    if pattern is not None and text and not re.fullmatch(pattern, text):
        raise RuleError(f"{field} 格式无效")
    return text


def _check_url(value, field):
    text = _as_text(value, field, limit=2048)
    parsed = urlsplit(text)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or not is_allowed_activity_host(parsed.hostname)):
        raise RuleError(f"{field} 必须为腾讯官方 HTTPS 地址")
    return text


def check_activity_url(value):
    return _check_url(value, "活动页面")


def _check_time(value, field, *, end=False):
    if value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise RuleError(f"{field} 时间格式无效")
    text = value.strip()
    if not text:
        return ""
    clock = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            clock = datetime.strptime(text, fmt)
            if fmt == "%Y-%m-%d":
                clock = clock.replace(hour=23 if end else 0, minute=59 if end else 0, second=59 if end else 0)
            break
        except ValueError:
            continue
    if clock is None:
        raise RuleError(f"{field} 时间格式应为 YYYY-MM-DD HH:MM:SS")
    return clock.strftime("%Y-%m-%d %H:%M:%S")


def _string_map(value, field, *, limit=20, key_pattern=r"[A-Za-z0-9_]{1,40}"):
    if value in (None, ""):
        return {}
    if not isinstance(value, dict) or len(value) > limit:
        raise RuleError(f"{field} 必须为字典且不超过 {limit} 项")
    result = {}
    for key, item in value.items():
        if not isinstance(key, str) or not re.fullmatch(key_pattern, key):
            raise RuleError(f"{field} 参数名无效")
        if key.lower() in SENSITIVE_KEYS:
            raise RuleError(f"规则不能包含账号凭证字段：{key}")
        if isinstance(item, bool) or not isinstance(item, (str, int)) or isinstance(item, float):
            raise RuleError(f"{field}.{key} 必须为字符串或整数")
        text = str(item)
        if len(text) > 500 or any(ch in text for ch in "\r\n\0"):
            raise RuleError(f"{field}.{key} 内容过长或包含非法字符")
        result[key] = text
    return result


def _check_json_body(value, field, depth=0):
    if depth > 6:
        raise RuleError(f"{field} 嵌套过深")
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if len(value) > 8000 or "\0" in value:
            raise RuleError(f"{field} 内容过长或无效")
        return value
    if isinstance(value, list):
        if len(value) > 100:
            raise RuleError(f"{field} 列表过长")
        return [_check_json_body(item, field, depth + 1) for item in value]
    if isinstance(value, dict):
        if len(value) > 100:
            raise RuleError(f"{field} 字段过多")
        result = {}
        for key, item in value.items():
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.\-]{1,60}", key):
                raise RuleError(f"{field} 字段名无效")
            if key.lower() in SENSITIVE_KEYS:
                raise RuleError(f"规则不能包含账号凭证字段：{key}")
            result[key] = _check_json_body(item, field, depth + 1)
        return result
    raise RuleError(f"{field} 包含不支持的数据类型")


def _validate_step(raw, index):
    label = f"第 {index} 步"
    if not isinstance(raw, dict):
        raise RuleError(f"{label} 必须为对象")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise RuleError(f"{label} 类型无效")
    allowed = {"name", "kind", "enabled"} | STEP_KEYS[kind]
    if set(raw) - allowed:
        raise RuleError(f"{label} 包含不支持的字段")
    name = _as_text(raw.get("name") or f"步骤 {index}", f"{label}名称", limit=60)
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise RuleError(f"{label} enabled 必须为 true 或 false")
    step = {"name": name, "kind": kind, "enabled": enabled}
    referer = _check_url(raw["referer"], f"{label} Referer") if raw.get("referer") else ""
    if kind == "ams":
        step.update(
            serviceType=_as_text(raw.get("serviceType") or "dnf", f"{label} sServiceType",
                                 limit=16, pattern=r"[a-z0-9_]{1,16}"),
            activityId=_as_text(str(raw.get("activityId", "")), f"{label} iActivityId",
                                limit=12, pattern=r"\d{1,12}"),
            flowId=_as_text(str(raw.get("flowId", "")), f"{label} iFlowId",
                            limit=12, pattern=r"\d{1,12}"),
            endpoint=_check_url(raw.get("endpoint") or DEFAULT_ENDPOINTS["ams"], f"{label} 地址"),
            referer=referer,
            extra=_string_map(raw.get("extra"), f"{label} 额外参数"))
    elif kind == "ide":
        chart_id = _as_text(str(raw.get("chartId", "")), f"{label} iChartId",
                            limit=12, pattern=r"\d{1,12}")
        step.update(
            chartId=chart_id,
            subChartId=_as_text(str(raw.get("subChartId") or chart_id), f"{label} iSubChartId",
                                limit=12, pattern=r"\d{1,12}"),
            token=_as_text(raw.get("token", ""), f"{label} sIdeToken", limit=2000,
                           pattern=r"[^\s\"'<>]+"),
            endpoint=_check_url(raw.get("endpoint") or DEFAULT_ENDPOINTS["ide"], f"{label} 地址"),
            referer=referer,
            extra=_string_map(raw.get("extra"), f"{label} 额外参数"))
    elif kind == "ceiba":
        step.update(
            bizId=_as_text(raw.get("bizId") or "tgclub", f"{label} bizId",
                           limit=24, pattern=r"[a-z0-9_]{1,24}"),
            actId=_as_text(str(raw.get("actId", "")), f"{label} actId",
                           limit=12, pattern=r"\d{1,12}"),
            flowId=_as_text(str(raw.get("flowId", "")), f"{label} flowId",
                            limit=12, pattern=r"\d{1,12}"),
            endpoint=_check_url(raw.get("endpoint") or DEFAULT_ENDPOINTS["ceiba"], f"{label} 地址"),
            referer=referer,
            extra=_string_map(raw.get("extra"), f"{label} 额外参数"))
    else:
        method = _as_text(raw.get("method") or "POST", f"{label} 方法", limit=8).upper()
        if method not in ("GET", "POST"):
            raise RuleError(f"{label} 请求方法只支持 GET 或 POST")
        url = _check_url(raw.get("url"), f"{label} 地址")
        body_type = _as_text(raw.get("bodyType") or "none", f"{label} bodyType", limit=8)
        if body_type not in ("none", "form", "json", "raw"):
            raise RuleError(f"{label} bodyType 无效")
        body = raw.get("body")
        if body_type == "none" or method == "GET":
            body_type, body = "none", None
        elif body_type == "form":
            body = _string_map(body if isinstance(body, dict) else {}, f"{label} 表单", limit=60)
        elif body_type == "json":
            body = _check_json_body(body if body is not None else {}, f"{label} JSON")
        else:
            body = _as_text(body if isinstance(body, str) else "", f"{label} 请求体",
                            limit=8000, allow_empty=True)
        headers = {}
        raw_headers = raw.get("headers") or {}
        if not isinstance(raw_headers, dict):
            raise RuleError(f"{label} 请求头无效")
        for key, value in raw_headers.items():
            if not isinstance(key, str) or key.lower() not in ALLOWED_HEADERS:
                raise RuleError(f"{label} 包含不允许保存的请求头")
            text = _as_text(value, f"{label} 请求头 {key}", limit=500)
            headers[ALLOWED_HEADERS[key.lower()]] = text
        step.update(method=method, url=url, referer=referer,
                    bodyType=body_type, body=body, headers=headers)
    return step


def validate_rule(raw):
    """严格校验并返回规范化规则副本；不修改传入对象。"""
    if not isinstance(raw, dict):
        raise RuleError("规则必须为 JSON 对象")
    allowed = {"version", "id", "name", "description", "url", "start", "end", "steps"}
    if set(raw) - allowed:
        raise RuleError("规则包含不支持的字段")
    version = raw.get("version", RULE_VERSION)
    if version != RULE_VERSION:
        raise RuleError("规则版本不匹配")
    identifier = raw.get("id")
    if not isinstance(identifier, str) or not RULE_ID.fullmatch(identifier):
        raise RuleError("规则 id 格式无效")
    name = _as_text(raw.get("name"), "活动名称", limit=60)
    description = _as_text(raw.get("description") or "", "活动说明", limit=300, allow_empty=True)
    url = _check_url(raw.get("url"), "活动页面")
    start = _check_time(raw.get("start"), "开始时间")
    end = _check_time(raw.get("end"), "截止时间", end=True)
    if start and end and start > end:
        raise RuleError("截止时间早于开始时间")
    steps = raw.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 40:
        raise RuleError("步骤数量必须为 1 到 40 个")
    normalized = [dict(_validate_step(step, index), enabled=step.get("enabled", True))
                  for index, step in enumerate(steps, 1)]
    if not any(step["enabled"] for step in normalized):
        raise RuleError("至少需要一个启用的步骤")
    return {"version": RULE_VERSION, "id": identifier, "name": name, "description": description,
            "url": url, "start": start, "end": end, "steps": normalized}


def new_rule_id(existing=()):
    while True:
        candidate = "custom_" + secrets.token_hex(5)
        if candidate not in existing:
            return candidate


def prepare_import(data, existing_ids=()):
    """导入时补齐/重建 id；字段非法仍会抛出 RuleError。"""
    if not isinstance(data, dict):
        raise RuleError("规则必须为 JSON 对象")
    value = dict(data)
    existing = set(existing_ids)
    current = value.get("id")
    if not isinstance(current, str) or not RULE_ID.fullmatch(current) or current in existing:
        value["id"] = new_rule_id(existing)
    value.setdefault("version", RULE_VERSION)
    return validate_rule(value)


def rules_directory(root=None):
    if root is not None:
        return Path(root)
    from desktop_storage import data_directory
    return data_directory() / "activities"


def load_rules(root=None):
    directory = rules_directory(root)
    if not directory.is_dir():
        return {}
    from desktop_storage import read_json
    rules = {}
    for path in sorted(directory.glob("*.json")):
        try:
            rule = validate_rule(read_json(path))
        except (OSError, ValueError):
            continue
        if path.stem == rule["id"]:
            rules[rule["id"]] = rule
    return rules


def save_rule(rule, root=None):
    from desktop_storage import write_json
    normalized = validate_rule(rule)
    write_json(rules_directory(root) / f"{normalized['id']}.json", normalized)
    return normalized


def delete_rule(rule_id, root=None):
    if not isinstance(rule_id, str) or not RULE_ID.fullmatch(rule_id):
        raise RuleError("规则 id 格式无效")
    path = rules_directory(root) / f"{rule_id}.json"
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def export_rule_file(rule, path):
    normalized = validate_rule(rule)
    Path(path).write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")


def import_rule_file(path, root=None):
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RuleError("规则文件不是有效的 JSON") from error
    existing = load_rules(root)
    rule = prepare_import(raw, existing)
    save_rule(rule, root)
    return rule


def _step_signature(step):
    """去掉展示名称与启停标记，用于判断采集步骤是否重复。"""
    return {key: value for key, value in step.items() if key not in ("name", "enabled")}


def append_steps(rule, captures):
    """把采集到的步骤追加到已有规则末尾，自动跳过重复步骤。"""
    current = validate_rule(rule)
    steps = list(current["steps"])
    signatures = {json.dumps(_step_signature(step), sort_keys=True, ensure_ascii=False)
                  for step in steps}
    added = 0
    for capture in captures:
        if len(steps) >= 40:
            break
        step = dict(capture.get("step") or capture)
        step["name"] = capture.get("name") or step.get("name") or f"步骤 {len(steps) + 1}"
        signature = json.dumps(_step_signature(step), sort_keys=True, ensure_ascii=False)
        if signature in signatures:
            continue
        signatures.add(signature)
        steps.append(step)
        added += 1
    if not added:
        raise RuleError("所选步骤已经在该活动里，无需重复追加")
    return validate_rule({**current, "steps": steps})


def _step_index(rule, index):
    steps = rule["steps"]
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(steps):
        raise RuleError("步骤序号无效")
    return index


def toggle_step(rule, index, enabled):
    """启用或禁用一个步骤；至少保留一个启用的步骤。"""
    normalized = validate_rule(rule)
    steps = normalized["steps"]
    index = _step_index(normalized, index)
    steps[index] = dict(steps[index], enabled=bool(enabled))
    if not any(step["enabled"] for step in steps):
        raise RuleError("至少需要一个启用的步骤")
    return validate_rule(normalized)


def move_step(rule, index, delta):
    """把步骤上移（delta=-1）或下移（delta=1）。"""
    normalized = validate_rule(rule)
    steps = normalized["steps"]
    index = _step_index(normalized, index)
    target = index + delta
    if delta not in (-1, 1) or not 0 <= target < len(steps):
        raise RuleError("步骤已经到边界，无法继续移动")
    steps[index], steps[target] = steps[target], steps[index]
    return validate_rule(normalized)


def remove_step(rule, index):
    """删除步骤；只保留一个步骤时拒绝删除。"""
    normalized = validate_rule(rule)
    steps = normalized["steps"]
    index = _step_index(normalized, index)
    if len(steps) <= 1:
        raise RuleError("至少需要保留一个步骤，不能删除最后一步")
    del steps[index]
    return validate_rule(normalized)


def build_rule(name, url, captures, *, description="", start="", end="", rule_id=None, existing=()):
    steps = []
    for index, capture in enumerate(captures, 1):
        step = dict(capture.get("step") or capture)
        step["name"] = capture.get("name") or step.get("name") or f"步骤 {index}"
        steps.append(step)
    return validate_rule({
        "version": RULE_VERSION, "id": rule_id or new_rule_id(existing), "name": name,
        "description": description, "url": url, "start": start, "end": end, "steps": steps,
    })


def _parse_pairs(raw):
    if not raw or not isinstance(raw, str):
        return {}
    try:
        return dict(parse_qsl(raw, keep_blank_values=True))
    except ValueError:
        return {}


def _query_map(query):
    result = {}
    for part in (query or "").split("&"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        result[key] = value
    return result


def _header(headers, name):
    if not isinstance(headers, dict):
        return ""
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name.lower():
            return str(value or "")
    return ""


def _extra_params(values, ignored):
    result = {}
    for key, value in values.items():
        if key in ignored or key.lower() in SENSITIVE_KEYS:
            continue
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,40}", key):
            continue
        text = str(value)
        if not text or len(text) > 500 or any(ch in text for ch in "\r\n\0"):
            continue
        result[key] = text
    return result


def _origin(parts):
    return f"{parts.scheme}://{parts.netloc}"


def _strip_sensitive_query(url):
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    if any(key.lower() in SENSITIVE_KEYS for key, _ in pairs):
        return ""
    return url


def analyze_request(method, url, headers=None, post_data="", resource_type=""):
    """把浏览器捕获到的请求解析为可执行步骤；无法识别或含凭证时返回 None。"""
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return None
    if not is_allowed_activity_host(parts.hostname):
        return None
    host = parts.hostname.lower()
    pathname = parts.path.lower()
    method = (method or "GET").upper()
    headers = headers or {}
    post_data = post_data if isinstance(post_data, str) else ""
    referer = _check_safe_referer(_header(headers, "Referer")) or _origin(parts) + "/"
    query = _query_map(parts.query)
    form = _parse_pairs(post_data)
    merged = {**query, **form}

    if "/ams/ame/amesvr" in pathname:
        activity_id = merged.get("iActivityId", "")
        flow_id = merged.get("iFlowId", "")
        if not (re.fullmatch(r"\d{1,12}", activity_id) and re.fullmatch(r"\d{1,12}", flow_id)):
            return None
        service_type = merged.get("sServiceType") or "dnf"
        if not re.fullmatch(r"[a-z0-9_]{1,16}", service_type):
            service_type = "dnf"
        name = f"AMS 领奖（{activity_id}/{flow_id}）"
        step = {"kind": "ams", "endpoint": _origin(parts) + parts.path,
                "serviceType": service_type, "activityId": activity_id, "flowId": flow_id,
                "referer": referer, "extra": _extra_params(form, IGNORED_AMS_KEYS)}
        return {"kind": "ams", "method": method, "url": url, "referer": referer, "name": name,
                "summary": f"AMS | {service_type} | 活动 {activity_id} | 流程 {flow_id}",
                "step": step}

    if (host == "ams.game.qq.com" or host.endswith(".ams.game.qq.com")) and pathname.startswith("/ide"):
        chart_id = merged.get("iChartId", "")
        token = merged.get("sIdeToken", "")
        if not (re.fullmatch(r"\d{1,12}", chart_id) and token and re.fullmatch(r"[^\s\"'<>]{1,2000}", token)):
            return None
        sub_chart = merged.get("iSubChartId") or chart_id
        if not re.fullmatch(r"\d{1,12}", sub_chart):
            sub_chart = chart_id
        name = f"星图 IDE 流程（{chart_id}）"
        step = {"kind": "ide", "endpoint": _origin(parts) + parts.path,
                "chartId": chart_id, "subChartId": sub_chart, "token": token,
                "referer": referer, "extra": _extra_params(form, IGNORED_IDE_KEYS)}
        return {"kind": "ide", "method": method, "url": url, "referer": referer, "name": name,
                "summary": f"IDE | 图表 {chart_id} | Token {token[:10]}…", "step": step}

    if (host == "xinyue.qq.com" or host.endswith(".xinyue.qq.com")) and "wpeindex" in pathname:
        body_json = {}
        if post_data.strip().startswith("{"):
            try:
                parsed_body = json.loads(post_data)
                if isinstance(parsed_body, dict):
                    body_json = parsed_body
            except ValueError:
                body_json = {}
        biz_id = str(body_json.get("biz_id") or "tgclub")
        act_id = str(body_json.get("act_id") or query.get("actId") or "")
        flow_id = str(body_json.get("flow_id") or query.get("flowId") or "")
        if not (re.fullmatch(r"[a-z0-9_]{1,24}", biz_id)
                and re.fullmatch(r"\d{1,12}", act_id) and re.fullmatch(r"\d{1,12}", flow_id)):
            return None
        name = f"心悦/Ceiba 领奖（{act_id}/{flow_id}）"
        step = {"kind": "ceiba", "endpoint": _origin(parts) + parts.path,
                "bizId": biz_id, "actId": act_id, "flowId": flow_id, "referer": referer, "extra": {}}
        return {"kind": "ceiba", "method": method, "url": url, "referer": referer, "name": name,
                "summary": f"CEIBA | {biz_id} | 活动 {act_id} | 流程 {flow_id}", "step": step}

    tracked = any(host == item or host.endswith("." + item) for item in TRACKED_HOSTS)
    if (resource_type or "").upper() in ("XHR", "FETCH") and tracked and method in ("GET", "POST"):
        clean_url = _strip_sensitive_query(url)
        if not clean_url:
            return None
        content_type = _header(headers, "Content-Type").lower()
        body_type, body = "none", None
        if method == "POST" and post_data:
            if "application/json" in content_type:
                try:
                    body = _check_json_body(json.loads(post_data), "请求体")
                    body_type = "json"
                except (ValueError, RuleError):
                    body = _as_text(post_data, "请求体", limit=8000, allow_empty=True)
                    body_type = "raw"
            elif "application/x-www-form-urlencoded" in content_type:
                body = _extra_params(form, set(), )
                body_type = "form"
            else:
                body = _as_text(post_data, "请求体", limit=8000, allow_empty=True)
                body_type = "raw"
        safe_headers = {}
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() in ALLOWED_HEADERS:
                text = str(value or "").strip()
                if text and len(text) <= 500 and "\n" not in text:
                    safe_headers[ALLOWED_HEADERS[key.lower()]] = text
        segments = [segment for segment in parts.path.split("/") if segment]
        short = "/".join(segments[-2:]) or host
        name = f"接口请求（{short}）"
        step = {"kind": "http", "method": method, "url": clean_url, "referer": referer,
                "bodyType": body_type, "body": body, "headers": safe_headers}
        return {"kind": "http", "method": method, "url": url, "referer": referer, "name": name,
                "summary": f"HTTP {method} | {host}{parts.path}", "step": step}
    return None


def _check_safe_referer(value):
    if not value:
        return ""
    parts = urlsplit(value)
    if (parts.scheme == "https" and parts.hostname and is_allowed_activity_host(parts.hostname)
            and not parts.username and not parts.password):
        return value
    return ""
