"""心悦特权专区。核定首次绑定、本机互组或受邀入队，抽奖券只按次确认使用。"""
import base64
import re
from contextlib import ExitStack
from urllib.parse import unquote

import requests

from activity_benefits import AUTH_ERRORS, STEPS, ceiba_identity, ceiba_request
from activity_binding import default_role
from activity_config import load_config
from activity_http import ActivityError, ActivityHttp, parse_json, run_step
from desktop_storage import read_json


MEMBERS = {1: "游戏家", 2: "游戏家 PRO", 3: "心悦 VIP1", 4: "心悦 VIP2",
           5: "心悦 VIP3", 6: "心悦 VIP4", 7: "心悦 VIP5", 10: "特邀会员"}
# 特权页的会员类型编码与 VIP 等级不同。
GIFTS = (
    ({10}, "130718", "130745"),
    ({3}, "130742", "130746"),
    ({4, 5}, "130743", "130785"),
    ({6, 7}, "130744", "130786"),
)
TITLES = {flow: name for name, flow in STEPS["xinyue"]}
ESCORTS = (("131666", "131323", "绑定角色消耗 100 点疲劳"),
           ("131665", "131322", "绑定角色消耗 50 点疲劳"),
           ("131664", "131305", "在线 30 分钟"))
NON_MEMBERS = {1, 2}
ALREADY_RECEIVED = ("已领", "已经领", "本周已完成", "重复领取")
ESCORT_REQUIREMENTS = ("疲劳不足", "疲劳消耗不足", "在线时长不足", "在线时间不足", "条件未",
                       "未满足", "不满足", "未达到", "未达标", "任务未完成", "未完成任务")


def _busy(error):
    return error.code in {"429", "190001", "99999", "-9999"} or any(
        word in str(error) for word in ("频繁", "维护", "稍后再试"))


def _number(data, field):
    value = data.get(field)
    if not str(value).isascii() or not str(value).isdigit():
        raise ActivityError("心悦未返回可确认的进度，请到官方页面核实")
    return int(value)


def _claim_received(flow, data):
    if str(data.get("ret")) not in {"0", "200"}:
        return False
    message = " ".join(str(data.get(key, "")) for key in ("msg", "sMsg", "message", "returnMsg", "errmsg"))
    warnings = ("重复", "暂无", "失败", "错误", "不足", "维护", "频繁", "失效", "过期")
    if any(word in message for word in ALREADY_RECEIVED + ESCORT_REQUIREMENTS + warnings):
        return False
    # 返利接口也用于探测维护状态。成功码和剩余余额都不能证明本次有返利。
    return flow != "131143" or any(
        re.fullmatch("[1-9][0-9]*", str(data.get(key))) for key in ("rebateAmount", "rebate", "amount"))


class _Xinyue:
    def __init__(self, http, session, config):
        self.http = http
        self.values = ceiba_identity(config["web_cookie"], session)
        self.qq = str(session["uin"]).lstrip("o0")
        self.session = session
        self.cookie = config["web_cookie"]
        self.role = None

    def request(self, flow, interval=2, *, team_arg=None):
        try:
            reply = ceiba_request(self.http, "xinyue", self.values, flow,
                                  role=self.role, min_interval=interval, team_arg=team_arg)
            if flow == "GetBindRole":
                return reply
            data = reply.get("data") or reply
            if isinstance(data, str):
                data = parse_json(data)
            if not isinstance(data, dict):
                raise ActivityError("心悦活动返回格式已变化，请到官方页面核实")
            if str(data.get("errCode", 0)) != "0":
                raise ActivityError("心悦未确认操作成功，请到官方页面核实", data["errCode"])
            return data
        except ActivityError as error:
            if error.code in AUTH_ERRORS:
                raise ActivityError("心悦授权失效，请重新扫码授权", error.code) from error
            if error.code == "300015":
                raise ActivityError("请先在心悦特权专区确认绑定角色") from error
            message = str(error)
            for value in (self.values.get("openid"), self.values.get("access_token"), self.values.get("skey"),
                          self.values.get("uin"), self.qq, team_arg):
                if value:
                    message = message.replace(value, "[已隐藏]")
            raise ActivityError(message, error.code) from error

    def read_role(self):
        data = self.request("GetBindRole")
        if str(data.get("ret")) == "300015" and data.get("roles") == []:
            return None
        roles = data.get("roles")
        if not isinstance(roles, list) or len(roles) != 1 or not isinstance(roles[0], dict):
            raise ActivityError("无法确定唯一的心悦角色，请在心悦特权专区确认绑定")
        role = roles[0]
        if not _number(role, "role_id") or not _number(role, "area_id"):
            raise ActivityError("心悦角色信息不完整，请到官方页面核实")
        owner = str(role.get("game_open_id", ""))
        if owner.isdigit() and owner.lstrip("0") != self.qq:
            raise ActivityError("心悦角色与当前 QQ 不一致，请在官方页面核实")
        return role

    def bind_info(self, *, allow_first=False, before_bind=None):
        self.role = self.read_role()
        if self.role is None:
            if not allow_first:
                raise ActivityError("心悦还未绑定角色，请执行心悦活动以核定助手主角色")
            self._bind_first_role(before_bind)

    def _bind_first_role(self, before_bind=None):
        verified = default_role(self.http, self.session, self.cookie)
        name, server = unquote(verified["sRoleName"]), unquote(verified["sAreaName"])
        area, role_id = verified["sArea"], verified["sRoleId"]
        if (not name or not server or name != self.session.get("roleName")
                or server != self.session.get("serverName") or role_id != str(self.session.get("sRoleId"))
                or area != str(self.session.get("sPartition"))):
            raise ActivityError("助手主角色与官网区服或角色不一致，未绑定心悦")
        target = {"game_open_id": self.qq, "game_app_id": "", "area_id": int(area),
                  "partition_id": int(area), "plat_id": 2, "role_id": role_id, "device": "pc", "flag": 0,
                  "role_name": base64.b64encode(name.encode()).decode(),
                  "partition_name": base64.b64encode(server.encode()).decode()}
        if before_bind:
            before_bind()
        try:
            ceiba_request(self.http, "xinyue", self.values, "BindRole", role=target)
        except ActivityError as error:
            if error.code:
                raise ActivityError("心悦未确认角色绑定，请到官方页面核实", error.code) from error
            print("心悦绑定结果未知，正在回查绑定状态。", flush=True)
        except (requests.RequestException, OSError, ValueError):
            print("心悦绑定响应不明确，正在回查绑定状态。", flush=True)
        self.bind_info()
        if (str(self.role.get("game_open_id")) != self.qq or str(self.role["role_id"]) != role_id
                or str(self.role["area_id"]) != area):
            self.role = None
            raise ActivityError("心悦未确认绑定到该助手主角色，已停止本次操作")
        print("已在心悦首次绑定并核实助手主角色。", flush=True)

    def member(self):
        level = _number(self.request("131053"), "value")
        if level not in MEMBERS:
            raise ActivityError("无法识别心悦会员等级，已跳过分级礼包")
        return level

    def team_size(self):
        size = _number(self.request("131111"), "num")
        if size > 2:
            raise ActivityError("心悦队伍人数异常，请到官方页面核实")
        return size

    def tickets(self):
        return _number(self.request("131051"), "remain")

    def role_key(self):
        return f"{self.role['area_id']}:{self.role['role_id']}"

    def escort_complete(self, flow):
        try:
            return _number(self.request(flow), "remain") > 0
        except ActivityError as error:
            # 官方对未获得的运镖令返回业务提示，而非 remain=0。
            if error.code == "40006" and "剩余量不满足" in str(error):
                return False
            raise

    def balances(self):
        return {"points": _number(self.request("131049"), "remain"),
                "coins": _number(self.request("131050"), "remain"),
                "tickets": self.tickets()}


def team_code_valid(value):
    return isinstance(value, str) and re.fullmatch(r"DNF[A-Za-z0-9]{6,40}", value) is not None


def _team_name(role):
    # GetBindRole 的角色名用 URL-safe Base64 返回，未提供时避免暴露本机备注或账号。
    encoded = role.get("role_name")
    if isinstance(encoded, str) and encoded:
        try:
            name = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True).decode()
            if name.strip() and name.isprintable():
                return name
        except ValueError:
            pass
    return "阿拉德冒险家"


def _team_code(client):
    code = client.request("131104", 3).get("code")
    if not team_code_valid(code):
        raise ActivityError("心悦未返回有效队伍码，请稍后核实")
    return code


def _check_members(client, count, expected=None):
    info = client.request("131111")
    if _number(info, "num") != count:
        raise ActivityError("心悦队伍人数已变化，请在官方页面核实")
    members = info.get("list") or []
    if not isinstance(members, list) or any(not isinstance(member, dict) for member in members):
        raise ActivityError("心悦队伍成员格式异常")
    ids = [str(m.get("uid") or "") for m in members]
    roster = [uid.strip() for uid in str(info.get("teamAllOpenId") or "").split(",") if uid.strip()]
    if roster:
        if members and (len(members) != count or any(uid and uid not in roster for uid in ids)):
            raise ActivityError("心悦队伍成员信息不一致，已停止组队")
        ids = roster
    if len(ids) != count or len(set(ids)) != count or (count and client.qq not in ids):
        raise ActivityError("心悦队伍成员无法确认，请在官方页面核实")
    if expected and set(ids) != expected:
        raise ActivityError("现有队员与指定搭档不符，已停止组队")
    if count == 1 and members and str(members[0].get("isCaptain", 1)) != "1":
        raise ActivityError("未确认心悦队长身份，已停止组队")


def _submit_once(client, flow, arg):
    try:
        client.request(flow, 3, team_arg=arg)
    except (requests.RequestException, OSError, ValueError):
        # 写请求可能已生效，交给后续查询核对，禁止重复建队或入队。
        print("心悦组队提交结果不明，正在回查队伍。", flush=True)


def ensure_team(client, size, *, partner=None, invitation="", partner_size=None, before_submit=None):
    """只使用指定本机搭档或邀请码，不退出原队、不改绑角色。"""
    if not client.role or type(size) is not int or size not in (0, 1):
        raise ActivityError("当前心悦角色或组队状态不适合自动组队")
    if (partner is None and not team_code_valid(invitation)) or (partner is not None and invitation):
        raise ActivityError("请指定一个心悦搭档或有效的邀请码")
    try:
        joiner = client
        if partner is not None:
            if not partner.role or partner.qq == client.qq:
                raise ActivityError("心悦组队需要两个不同的已绑定账户")
            if partner_size is None:
                partner_size = partner.team_size()
            if type(partner_size) is not int or partner_size not in (0, 1) or size + partner_size > 1:
                raise ActivityError("搭档已有队伍，无法直接合队")
            leader, joiner = (partner, client) if partner_size else (client, partner)
            if not size and not partner_size:
                _check_members(leader, 0)
                _check_members(joiner, 0)
                if before_submit:
                    before_submit()
                _submit_once(leader, "131103", _team_name(leader.role))
            _check_members(leader, 1)
            invitation = _team_code(leader)
        elif size:
            raise ActivityError("当前账户已建队，无法直接加入其他队伍")

        _check_members(joiner, 0)
        team = joiner.request("131114", 3, team_arg=invitation).get("teamInfo")
        if (not isinstance(team, dict) or team.get("teamCode") != invitation
                or _number(team, "teamLimit") != 2 or _number(team, "teamMemberNum") != 1):
            raise ActivityError("心悦邀请码已失效或队伍已满，未申请加入")
        if before_submit:
            before_submit()
        _submit_once(joiner, "131113", invitation)
        expected = {client.qq, partner.qq} if partner else None
        for participant in (client, partner) if partner else (client,):
            _check_members(participant, 2, expected)
            if _team_code(participant) != invitation:
                raise ActivityError("心悦回查队伍码不一致，请到官方页面核实")
        return 2
    except (requests.RequestException, OSError, ValueError) as error:
        raise ActivityError("未能确认心悦组队结果，请先到官方页面核实") from error


def query_xinyue_status(http, session, config):
    """只查询绑定、会员、队伍和余额，不代替用户绑定、入队或领取。"""
    client = _Xinyue(http, session, config)
    client.bind_info()
    level = client.member()
    return {"level": level, "member": MEMBERS[level], "team_size": client.team_size(), **client.balances()}


def draw_xinyue(http, session, config, count, *, role=None, reserve=0, assets=None, before_submit=None):
    """先核对余额，逐张使用并复查扣减。失败或结果不确定时停止，不重发。"""
    if type(count) is not int or not 1 <= count <= 30:
        raise ActivityError("心悦单次可抽 1 至 30 次")
    client = _Xinyue(http, session, config)
    client.bind_info()
    if role is not None and client.role_key() != role:
        raise ActivityError("心悦绑定角色已变化，请刷新后重新确认")
    if client.team_size() != 2:
        raise ActivityError("荣耀镖局需两人组队，未使用抽奖券")
    before = client.tickets()
    if type(reserve) is not int or reserve < 0:
        raise ActivityError("保留抽奖券数量无效")
    if before < count:
        raise ActivityError(f"心悦抽奖券仅剩 {before} 张，不足 {count} 张，未开始抽奖")
    if before - count < reserve:
        raise ActivityError("抽奖后会低于保留数量，未使用抽奖券")
    for index in range(1, count + 1):
        if before_submit:
            before_submit()
        try:
            client.request("131324", 3)
            remaining = client.tickets()
        except (ActivityError, requests.RequestException, ValueError, OSError) as error:
            reason = str(error) if isinstance(error, ActivityError) else "网络或返回数据异常"
            raise ActivityError(f"已确认 {index - 1} 次，第 {index} 次未能确认。{reason}。请先在心悦核实余额") from error
        if remaining != before - index:
            raise ActivityError(f"第 {index} 次抽奖后余额异常，现有 {remaining} 张。已停止，请到心悦核实")
        if assets is not None:
            assets["xinyue_tickets"] = remaining
    return f"心悦抽奖完成 {count} 次，抽奖券从 {before} 张减至 {remaining} 张"


def _check_team_settings(directory, client, folder, partner, fixed):
    """查询队伍时另一方可能已关闭组队或改选搭档，每次写入前重读双方设置。"""
    try:
        accounts = read_json(directory.parent.parent / "accounts.json")
        members = {a["id"] for a in accounts}
        for path, account, expected in ((directory, client, folder.name), (folder, partner, directory.name)):
            current = load_config(path)
            session = read_json(path / "session.json")
            if (path.name not in members or "xinyue" not in current["enabled"] or not current["xinyue_auto_team"]
                    or current["xinyue_invitation"] or current["xinyue_partner"] != (expected if fixed else "")
                    or current["web_cookie"] != account.cookie or not isinstance(session, dict)
                    or str(session.get("uin", "")).lstrip("o0") != account.qq):
                raise ActivityError("心悦组队配置或固定搭档已变化，已停止组队")
            if account.role is None and any(session.get(field) != account.session.get(field)
                                            for field in ("sRoleId", "sPartition", "roleConfirmed", "uniqueRoleId")):
                raise ActivityError("搭档的首选角色已变化，未提交绑定")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ActivityError("无法核实双方的心悦组队配置，已停止组队") from error


def auto_team(client, size, config, directory, *, level=None):
    """先匹配本机已有绑定的队友。只为选定的未绑定搭档核定角色。"""
    if size == 2 or not config.get("xinyue_auto_team", True):
        return size
    invitation = config.get("xinyue_invitation", "")
    fixed = config.get("xinyue_partner", "")
    if fixed and invitation:
        raise ActivityError("固定搭档和邀请码不能同时使用，请核对配置")
    if invitation:
        return ensure_team(client, size, invitation=invitation)
    if directory is None or directory.parent.name != "accounts":
        if fixed:
            raise ActivityError("无法确认本机固定搭档，已停止组队")
        return size
    index = directory.parent.parent / "accounts.json"
    if not index.exists():
        if fixed:
            raise ActivityError("未找到本机固定搭档，已停止组队")
        return size
    accounts = read_json(index)
    if not isinstance(accounts, list) or not any(isinstance(a, dict) and a.get("id") == directory.name for a in accounts):
        raise ActivityError("当前账号不在本机账户列表，已停止自动组队")
    with ExitStack() as stack:
        candidate = unbound = None
        best = (-1, -1)
        seen = {client.qq}
        for account in accounts:
            identifier = account.get("id") if isinstance(account, dict) else None
            if not isinstance(identifier, str) or not re.fullmatch("[a-f0-9]{32}", identifier) or identifier == directory.name:
                continue
            if fixed and identifier != fixed:
                continue
            folder = directory.parent / identifier
            try:
                settings = load_config(folder)
                if settings.get("xinyue_partner", "") != (directory.name if fixed else ""):
                    continue
                if ("xinyue" not in settings["enabled"] or not settings["xinyue_auto_team"]
                        or settings["xinyue_invitation"] or not settings["web_cookie"]):
                    continue
                account_session = read_json(folder / "session.json")
                if not isinstance(account_session, dict) or not account_session.get("uin"):
                    continue
                http = ActivityHttp()
                stack.callback(http.session.close)
                other = _Xinyue(http, account_session, settings)
                if other.qq in seen:
                    continue
                seen.add(other.qq)
                other.role = other.read_role()
                if other.role is None:
                    if unbound is None:
                        unbound = folder, other
                    continue
                other_size = other.team_size()
                if size + other_size > 1:
                    continue
                same_tier = bool(fixed) or level is None or (level in NON_MEMBERS) == (other.member() in NON_MEMBERS)
            except ActivityError as error:
                if _busy(error):
                    raise
                print("候选队友的授权、角色或队伍未确认，已跳过。", flush=True)
                continue
            except (OSError, ValueError, KeyError):
                print("候选队友登录数据不可用，已跳过。", flush=True)
                continue
            if (same_tier, other_size) > best:
                best = (same_tier, other_size)
                candidate = folder, other
            if same_tier and size + other_size == 1:
                break
        if candidate or unbound:
            folder, partner = candidate or unbound

            def verify():
                _check_team_settings(directory, client, folder, partner, fixed)

            if not candidate:
                _check_members(client, size)
                verify()
                partner.bind_info(allow_first=True, before_bind=verify)
            verify()
            return ensure_team(client, size, partner=partner, partner_size=best[1] if candidate else None,
                               before_submit=verify)
    if fixed:
        raise ActivityError("固定搭档不可用，请核对双方的搭档选择、授权和队伍状态。未匹配其他账户")
    return size


def _claim(client, summary, flow, title=None, interval=2, *, escort=False):
    name = title or TITLES[flow]

    def submit():
        try:
            result = client.request(flow, interval)
        except ActivityError as error:
            if error.code is None or error.code in AUTH_ERRORS or _busy(error):
                raise
            message = str(error)
            if flow == "131143" and "暂无可领取的返利" in message:
                print("心悦暂无可领取的返利。", flush=True)
            elif any(word in message for word in ALREADY_RECEIVED):
                print(f"[{name}] 已领取，无需重复领取", flush=True)
            else:
                if escort and any(word in message for word in ESCORT_REQUIREMENTS):
                    summary["escort_pending"] = True
                summary["pending"].append(f"{name}：{error}")
                print(f"[{name}] {error}", flush=True)
            return False
        if _claim_received(flow, result):
            summary.setdefault("receipts", []).append(name)
        return True

    return run_step(summary, name, submit)


def _claim_escorts(client, summary):
    for state_flow, flow, requirement in ESCORTS:
        if client.escort_complete(state_flow):
            print(f"[{TITLES[flow]}] 本周已完成", flush=True)
            continue
        name = f"{TITLES[flow]}（{requirement}）"
        if _claim(client, summary, flow, name, escort=True) is None:
            return False
    return True


def run_xinyue_recovery(http, session, config, summary):
    """只复查已绑定角色的本周运镖，不绑定、组队或处理其他奖励。"""
    client = _Xinyue(http, session, config)
    client.bind_info()
    if client.team_size() != 2:
        print("荣耀镖局队伍未满，跳过运镖复查。", flush=True)
        return
    if client.member() in NON_MEMBERS:
        print("当前会员无运镖资格，跳过运镖复查。", flush=True)
        return
    _claim_escorts(client, summary)


def run_xinyue(http, session, config, summary, check_only, *, directory=None):
    client = _Xinyue(http, session, config)
    if check_only:
        return

    client.bind_info(allow_first=True)
    level = client.member()
    assets = summary.setdefault("assets", {})
    assets["xinyue_level"] = MEMBERS[level]
    print(f"心悦会员等级：{MEMBERS[level]}", flush=True)
    size = client.team_size()
    if size < 2 and config.get("xinyue_auto_team", True):
        try:
            size = auto_team(client, size, config, directory, level=level)
        except ActivityError as error:
            if error.code in AUTH_ERRORS or _busy(error):
                raise
            size = None
            message = f"心悦组队未确认：{error}"
            summary["pending"].append(message)
            print(message, flush=True)
    if size is not None:
        print(f"荣耀镖局队伍：{size}/2 人", flush=True)
        summary["actions"].append({"action": "荣耀镖局队伍", "result": f"{size}/2 人"})
        summary["xinyue_team_size"] = size
        assets["xinyue_team"] = size
    gifts = [("130233", None), ("131143", None)]
    for tiers, weekly, monthly in GIFTS:
        if level in tiers:
            gifts.extend(((weekly, "心悦周礼包"), (monthly, "心悦月礼包")))
            break
    else:
        print("本账户暂无会员周月礼包资格。", flush=True)
    for flow, title in gifts:
        if _claim(client, summary, flow, title, 10) is None:
            return

    if size == 2 and level in NON_MEMBERS:
        message = f"{MEMBERS[level]} 无运镖资格，仅限特邀或心悦会员"
        summary["actions"].append({"action": message, "result": "跳过"})
        print(message + "。已保留队伍，跳过运镖及加成。", flush=True)
    elif size == 2:
        if not _claim_escorts(client, summary) or _claim(client, summary, "131432") is None:
            return
    elif size is not None:
        message = ("未找到可组队的本机账户，请为第二个账号开启心悦自动组队，或填写邀请码"
                   if config.get("xinyue_auto_team", True) else "心悦自动组队已关闭，请在心悦专区自行组队")
        summary["pending"].append(message)
        print(message, flush=True)

    balances = client.balances()
    assets.update(xinyue_points=balances["points"], xinyue_coins=balances["coins"], xinyue_tickets=balances["tickets"])
    print("心悦成就点 {points}，勇士币 {coins}，抽奖券 {tickets} 张".format(**balances), flush=True)
