"""登仙录·鉴宝。自动领帖、抽奖和累计领奖，灵石兑换只由用户单独确认。"""
import re
import time
from dataclasses import dataclass

from activity_catalog import ACTIVITIES, available_activities, beijing_stamp
from activity_config import load_config
from activity_http import RATE_LIMIT_CODES, ActivityError, AssistantAuthError, parse_json
from desktop_storage import read_json
from native_client import encode_form, xxtea_decrypt, xxtea_encrypt

KEY = "jianbao26"
DRAW_LABEL = "使用鉴宝帖快速抽奖"
ACTIVITY_ID = "1064"
ENDPOINT = "https://dzhu.qq.com/zangyi/activity/act?r=treasure/"
COMMUNITY = "https://api.dnfhelper.qq.com/"
TOPIC_ID = "407206"
MAX_FEED_PAGES = 3
MAX_DETAILS = 4
LIKE_TASK = "treasure_times_like"
SHARE_TASK = "treasure_times_share"
ROLE_FIELDS = ("uin", "userId", "sPartition", "areaId", "sRoleId", "uniqueRoleId")
INTERACTION_PENDING = {LIKE_TASK: "待点赞", SHARE_TASK: "待分享"}
TASKS = {
    "treasure_times_login": ("登录游戏", 1),
    "treasure_times_visit": ("进入活动页面", 3),
    LIKE_TASK: ("点赞一条动态", 1),
    SHARE_TASK: ("每周分享活动", 3),
}
MILESTONES = {f"treasure_cum_{n}": n for n in (15, 25, 50, 105)}
STATUS = {0: "未达成", 1: "待领取", 2: "已领取", 3: "暂不可领", 9: "暂不可领"}


def interaction_status(info):
    """只从已校验的鉴宝进度取出两项互动状态。"""
    return {key: info["taskList"][key]["status"] for key in INTERACTION_PENDING}


class Treasure:
    def __init__(self, http, session):
        if KEY not in available_activities():
            raise ActivityError("鉴宝活动当前未开放")
        if not all(session.get(k) for k in ("uin", "userId", "token")):
            raise AssistantAuthError("助手登录不完整，请更新助手登录")
        if session.get("roleConfirmed") is not True or not all(
                re.fullmatch(r"[1-9][0-9]*", str(session.get(k, ""))) for k in ("sPartition", "sRoleId", "areaId")):
            raise ActivityError("请在角色管理中核定助手角色和区服后再参与鉴宝")
        self.http = http
        self.identity = tuple(session.get(k) for k in ROLE_FIELDS)
        self.day = beijing_stamp()[:10]
        self.http.deadline = min(ACTIVITIES[KEY][1], self.day + " 23:59:59")
        self.params = {
            "activityId": ACTIVITY_ID, "source": "dz", "gameId": "10014", "cCurrentGameId": "10014",
            "uin": session["uin"], "userId": session["userId"], "token": session["token"],
            "areaId": session["areaId"], "serverId": session["sPartition"],
            "originalRoleId": session["sRoleId"], "roleId": session.get("uniqueRoleId", ""),
        }

    def call(self, action, **params):
        if action not in ("getInfo", "pickUpTaskReward", "lottery", "pickUpCumReward", "exchange", "taskComplete"):
            raise ActivityError("不支持此鉴宝操作")
        if action == "taskComplete" and params != {"taskId": SHARE_TASK}:
            raise ActivityError("鉴宝仅支持记录本周打开分享面板的操作")
        data = self._post(ENDPOINT + action, {**self.params, **params})
        if not isinstance(data, dict):
            raise ActivityError("鉴宝返回数据不完整，已停止操作")
        return data

    def community(self, action, **params):
        if action not in ("moment/hottopiclist", "circle/momentlist", "moment/detail", "moment/like"):
            raise ActivityError("不支持此社区操作")
        data = {k: self.params[k] for k in ("userId", "uin", "token", "gameId", "cCurrentGameId")}
        data.update(cGameId="1006", cLoginType="1", cRand=str(int(time.time() * 1000)))
        payload = {**params, **data}
        if action == "moment/like":
            # 新版 /moment/like 必须 XXTEA 加密，明文会返回 returnCode=0 但点赞不生效
            return self._post(
                COMMUNITY + action,
                xxtea_encrypt(encode_form(payload)),
                community=True,
                encrypted=True,
                headers={
                    "content-type": "application/octet-stream",
                    "content-encrypt": "",
                    "accept-encrypt": "",
                })
        return self._post(COMMUNITY + action, payload, community=True)

    def _post(self, url, data, *, community=False, headers=None, encrypted=False):
        if self.day != beijing_stamp()[:10]:
            raise ActivityError("北京时间已跨天，停止本次鉴宝，请重新执行")
        options = {"headers": headers} if headers else {}
        response = self.http.request("POST", url, data=data, **options)
        if response.is_redirect:
            raise ActivityError("鉴宝请求跳转，未继续操作，请在助手核对登录")
        if encrypted:
            raw = response.content
            if not raw.lstrip().startswith(b"{"):
                try:
                    raw = xxtea_decrypt(raw)
                except ValueError as error:
                    raise ActivityError("鉴宝加密响应无法解密，请稍后重试") from error
            reply = parse_json(raw.decode("utf-8", "replace"))
        else:
            reply = parse_json(response.text)
        codes = [str(reply.get("returnCode")), str(reply.get("result", 0 if community else None))]
        if "-30003" in codes:
            raise AssistantAuthError("鉴宝助手登录失效，请更新助手登录")
        for code in codes:
            if code != "0":
                number = code if re.fullmatch(r"-?[0-9]{1,10}", code) else "未知"
                raise ActivityError(f"鉴宝请求未成功（{number}），请在助手核对活动状态", number)
        return reply.get("data")

    def info(self):
        data = self.call("getInfo")
        for key in ("remainTimes", "usedTimes", "stone"):
            _number(data, key)
        for field, expected in (("taskList", TASKS), ("cumRewardList", MILESTONES)):
            rows = data.get(field)
            if not isinstance(rows, list) or len(rows) != len(expected):
                raise ActivityError("鉴宝任务或奖励目录已变化，已暂停操作")
            indexed = {}
            for row in rows:
                if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                        or row["id"] not in expected or row["id"] in indexed):
                    raise ActivityError("鉴宝任务或奖励编号不匹配，已暂停操作")
                if _number(row, "status") not in STATUS:
                    raise ActivityError("鉴宝领取状态未知，已暂停操作")
                if field == "cumRewardList" and row.get("conditionVal") != expected[row["id"]]:
                    raise ActivityError("鉴宝累计奖励条件已变化，已暂停操作")
                indexed[row["id"]] = row
            data[field] = indexed
        return data


def _number(data, key):
    value = data.get(key)
    if type(value) is not int or value < 0:
        raise ActivityError(f"鉴宝数据 {key} 无效，已停止，请到助手核对")
    return value


def _record(summary, label, status, *, receipt=False):
    summary["actions"].append({"action": label, "result": status})
    if receipt:
        summary.setdefault("receipts", []).append(f"鉴宝 · {label} · {status}")
    print(f"[鉴宝] {label}  {status}", flush=True)


def _claim(client, summary, info, field, key, label):
    if field == "taskList":
        client.call("pickUpTaskReward", taskId=key)
    else:
        client.call("pickUpCumReward", rewardId=key)
    updated = client.info()
    if updated[field][key]["status"] != 2:
        raise ActivityError(f"{label}领取结果未确认，停止后续操作，请在助手核对")
    if field == "taskList":
        delta = updated["remainTimes"] - info["remainTimes"]
        if delta != TASKS[key][1]:
            raise ActivityError(f"{label}已变为已领取，但鉴宝帖变化不符，请核对余额")
        result = f"+{delta} 帖"
    else:
        result = "已领取"
    _record(summary, label, result, receipt=True)
    return updated


def _draw(client, summary, info):
    count = info["remainTimes"]
    if count > 200:  # 本期 32 天，每日 5 帖、每周 3 帖。
        raise ActivityError("鉴宝帖数量超出本期范围，未抽奖，请核对")
    for index in range(count):
        if "gameInfo" not in info:
            raise ActivityError("无法确认当前是否在挑战，已暂停快速抽奖")
        game = info["gameInfo"]
        if isinstance(game, dict) and game.get("stage") == "pick":
            _record(summary, "快速抽奖", "挑战未结束")
            break
        if game is not None and (not isinstance(game, dict) or game.get("stage") != "settled"):
            raise ActivityError("鉴宝挑战状态未知，已暂停快速抽奖")
        result = client.call("lottery")
        amount = _number(result, "amount")
        updated = client.info()
        if (amount <= 0 or updated["remainTimes"] != info["remainTimes"] - 1
                or updated["usedTimes"] != info["usedTimes"] + 1
                or updated["stone"] != info["stone"] + amount
                or any(k in result and result[k] != updated[k] for k in ("remainTimes", "stone"))):
            raise ActivityError("快速抽奖后鉴宝帖、累计次数或灵石变化未确认，已停止，请到助手核对")
        _record(summary, f"快速抽奖 {index + 1}/{count}", f"+{amount} 灵石", receipt=True)
        info = updated
    return info


def _collect(client, summary, info, *, draw, recovery):
    claimed = set()
    waiting = set()
    tasks = list(TASKS)
    # 只利用领奖和抽奖的回查响应。每轮追加至少领取一项，且同一任务或档位只提交一次。
    while tasks:
        for key in tasks:
            status = info["taskList"][key]["status"]
            if status == 1:
                info = _claim(client, summary, info, "taskList", key, TASKS[key][0])
                claimed.add(key)
                waiting.discard(key)
            elif status == 0 and key in INTERACTION_PENDING and not recovery:
                waiting.add(key)
        if draw and info["remainTimes"]:
            info = _draw(client, summary, info)
            if info["remainTimes"]:  # 未结束的挑战保持暂停
                draw = False
        for key, count in MILESTONES.items():
            if key not in claimed and info["cumRewardList"][key]["status"] == 1:
                if info["usedTimes"] < count:
                    raise ActivityError("鉴宝累计次数与奖励条件不符，请在助手核对")
                info = _claim(client, summary, info, "cumRewardList", key, f"累计鉴宝 {count} 次")
                claimed.add(key)
        tasks = [key for key, status in interaction_status(info).items() if key in waiting and status == 1]
    for key in claimed:
        field = "taskList" if key in TASKS else "cumRewardList"
        if info[field][key]["status"] != 2:
            raise ActivityError("鉴宝已领取项目的状态发生变化，已停止自动处理，请核对领取记录")
    return info, claimed


def _matches_topic(moment):
    topics = moment.get("topic")
    return isinstance(topics, list) and any(isinstance(t, dict) and str(t.get("id")) == TOPIC_ID for t in topics)


def _topic_moments(client):
    """先看热门话题置顶动态。已赞时从圈子里找同一话题的新动态。"""
    hot = client.community("moment/hottopiclist")
    if isinstance(hot, dict) and isinstance(hot.get("list"), list):
        for topic in hot["list"]:
            if isinstance(topic, dict) and str(topic.get("id")) == TOPIC_ID and isinstance(topic.get("momentList"), list):
                yield from topic["momentList"]
    for page in range(1, MAX_FEED_PAGES + 1):
        feed = client.community("circle/momentlist", cleId="4716", tagId="0", fromTime="0", fromId="0",
                                fromIds="", labels="", sortType="2", page=str(page) if page > 1 else "",
                                apiVersion="1", cornerVersion="v2")
        if not isinstance(feed, dict) or not isinstance(feed.get("list"), list) or not feed["list"]:
            break
        yield from (m for m in feed["list"] if isinstance(m, dict) and _matches_topic(m))
        if str(feed.get("hasMore")) != "1":
            break


def _find_moment(client):
    seen = set()
    for moment in _topic_moments(client):
        if not isinstance(moment, dict) or str(moment.get("isLike")) == "1":
            continue
        mid = str(moment.get("momentId", ""))
        if mid in seen or not re.fullmatch(r"[1-9][0-9]{0,19}", mid):
            continue
        seen.add(mid)
        # 列表曾将已赞标作 0。必须在详情再次核对本人点赞状态、公开范围和话题。
        detail = client.community("moment/detail", momentId=mid)
        if (isinstance(detail, dict) and str(detail.get("momentId")) == mid and _matches_topic(detail)
                and str(detail.get("gameId")) == client.params["gameId"] and detail.get("secret") == "公开"
                and str(detail.get("isLike")) == "0" and detail.get("userId")
                and str(detail["userId"]) != str(client.params["userId"])):
            return mid
        if len(seen) >= MAX_DETAILS:
            break
    return None


def _like_due(info):
    row = info["taskList"][LIKE_TASK]
    return (row["status"] == 0 and type(row.get("conditionVal")) is int and row["conditionVal"] == 1
            and (row.get("type"), row.get("keys"), row.get("refreshCycle")) == ("dz_view", "like_count", "day"))


def _like_error(client, summary, error, *, submitted=False):
    if (isinstance(error, AssistantAuthError) or getattr(error, "code", None) in RATE_LIMIT_CODES
            or client.day != beijing_stamp()[:10]):
        raise error
    reason = str(error) if isinstance(error, ActivityError) else "网络或本地数据异常"
    result = "提交结果未确认，今日不重试" if submitted else "未提交"
    print(f"[鉴宝] 自动点赞{result}（{reason}）", flush=True)
    _record(summary, "自动点赞", "待核对" if submitted else "未提交")


def _daily_like(client, info, directory, summary, *, manual):
    if info["taskList"][LIKE_TASK]["status"] != 0:
        return info
    marker = directory / f"jianbao-like-{client.day}.lock"
    if manual:
        # 用户刚确认已点赞。即使进度同步较慢，今天的定时任务也不再尝试。
        marker.touch()
        return info
    if not _like_due(info):
        print("[鉴宝] 点赞任务条件不符，跳过自动点赞。", flush=True)
        return info
    if marker.exists():
        _record(summary, "今日不重复点赞", "待核对")
        return info

    print("[鉴宝] 正在查找「明渊鉴宝」话题里未赞的公开动态。", flush=True)
    try:
        mid = _find_moment(client)
    except (ActivityError, OSError, ValueError) as error:
        _like_error(client, summary, error)
        return info
    if not mid:
        _record(summary, "未找到可赞的明渊鉴宝动态", "已跳过")
        return info

    # 读取社区期间，官方任务可能已达标。进度或身份无法确认时不能按旧数据领奖。
    info = client.info()
    if not _like_due(info):
        return info
    current = read_json(directory / "session.json")
    if (not isinstance(current, dict) or current.get("roleConfirmed") is not True
            or tuple(current.get(k) for k in ROLE_FIELDS) != client.identity
            or current.get("token") != client.params["token"]):
        raise ActivityError("账号或角色已变化，请重新执行鉴宝")
    config = load_config(directory)
    if KEY not in config["enabled"] or not config["jianbao_like"]:
        raise ActivityError("鉴宝设置已变化，未继续执行，请核对后重试")
    # 发送前原子占位。进程退出或回包丢失都不重发，也不存储授权或动态内容。
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        _record(summary, "今日不重复点赞", "待核对")
        return info
    try:
        client.community("moment/like", momentId=mid, roleId=client.params["originalRoleId"], type="1")
    except (ActivityError, OSError, ValueError) as error:
        _like_error(client, summary, error, submitted=True)
    else:
        _record(summary, "明渊鉴宝动态点赞", "已提交")
    updated = client.info()
    if _like_due(updated):
        # 社区和活动进度可能异步同步。沿用 ActivityHttp 的间隔，只多读一次，绝不重发点赞。
        print("[鉴宝] 点赞进度尚未同步，再查询一次。", flush=True)
        updated = client.info()
    return updated


def _open_weekly_share(client, info, show_share):
    row = info["taskList"][SHARE_TASK]
    if row["status"] != 0:
        return info
    if (type(row.get("conditionVal")) is not int or row["conditionVal"] != 1
            or (row.get("type"), row.get("keys"), row.get("refreshCycle")) != ("share", "share", "week")):
        print("[鉴宝] 每周分享条件已变化，跳过分享面板。", flush=True)
        return info
    if show_share(str(client.params["uin"])[-4:]) is not True:
        print("[鉴宝] 分享面板未显示，保留待分享状态。", flush=True)
        return info
    # 本期按打开活动分享面板记录进度。面板只提供公开链接，从不向好友发送消息。
    print("[鉴宝] 已打开每周分享面板，未发送消息。正在核对任务进度。", flush=True)
    client.call("taskComplete", taskId=SHARE_TASK)
    updated = client.info()
    if updated["taskList"][SHARE_TASK]["status"] == 0:
        print("[鉴宝] 官方尚未确认分享进度，本轮不再尝试。", flush=True)
    return updated


def run_jianbao(http, session, summary, *, check_only, draw, recovery=False, show_share=None, renew=None,
                directory=None, auto_like=False, collect_only=False):
    if summary.get("auth_expired"):
        raise AssistantAuthError("助手登录失效，已跳过鉴宝")
    client = Treasure(http, session)
    try:
        info = client.info()
    except AssistantAuthError:
        # 只允许首次只读查询恢复一次。发起任何互动、领取或抽奖后都不重试。
        if check_only or recovery or renew is None:
            raise
        print("[鉴宝] 助手登录已失效，请用原 QQ 扫码。核对角色后继续本次鉴宝。", flush=True)
        current = renew()
        if not current:
            raise AssistantAuthError("未恢复助手登录，未继续鉴宝")
        if (client.day != beijing_stamp()[:10] or current.get("roleConfirmed") is not True
                or any(not session.get(k) or current.get(k) != session[k] for k in ROLE_FIELDS)):
            raise ActivityError("日期、账号或角色已变化，已停止鉴宝，请核对后重新执行")
        client = Treasure(http, current)
        info = client.info()
    summary["auth_expired"] = False
    print(f"[鉴宝] 可用 {info['remainTimes']} 帖，累计 {info['usedTimes']} 次，灵石 {info['stone']}。", flush=True)
    claimed = set()
    if not check_only:
        if show_share and not recovery and not collect_only:
            info = _open_weekly_share(client, info, show_share)
        if not recovery and directory is not None and (auto_like or collect_only):
            info = _daily_like(client, info, directory, summary, manual=collect_only)
        draw = draw and not recovery
        before = info["usedTimes"]
        info, claimed = _collect(client, summary, info, draw=draw, recovery=recovery)
        if not draw or (not info["remainTimes"] and info["usedTimes"] == before):
            _record(summary, "快速抽奖", "未启用" if not draw else "暂无鉴宝帖")
    for key, (label, _) in TASKS.items():
        if key not in claimed:
            status = info["taskList"][key]["status"]
            result = INTERACTION_PENDING.get(key, STATUS[0]) if status == 0 else STATUS[status]
            _record(summary, label, result)
    for key, count in MILESTONES.items():
        if key not in claimed:
            _record(summary, f"累计鉴宝 {count} 次", STATUS[info["cumRewardList"][key]["status"]])
    summary["jianbao_interactions"] = interaction_status(info)
    summary["jianbao_day"] = client.day
    if not check_only and summary["jianbao_interactions"][LIKE_TASK] == 0:
        print("[鉴宝] 官方尚未确认明渊鉴宝点赞进度。可稍后补领，或右键账户选择“鉴宝点赞…”核对。", flush=True)
    _record(summary, f"剩余 {info['remainTimes']} 帖 · 累计 {info['usedTimes']} 次", f"{info['stone']} 灵石")
    if not check_only and any(row["status"] in (0, 1) for row in info["taskList"].values()):
        # 当天稍后登录游戏、点赞或分享后，补领只领取已达标的奖励。
        summary["needs_recovery"] = True


@dataclass(frozen=True)
class StoneReward:
    key: str
    name: str
    cost: int
    used: int
    limit: int
    stock: int
    status: str

    @property
    def available(self):
        return self.status == "可兑换"


def _shop(client):
    info = client.call("getInfo")
    balance = _number(info, "stone")
    rows = info.get("exchangeList")
    if not isinstance(rows, list) or not rows:
        raise ActivityError("暂未获取到鉴宝兑换目录，请刷新重试")
    items = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ActivityError("灵石商品信息不完整，请刷新")
        key, gifts = row.get("id"), row.get("rewardList")
        if (not isinstance(key, str) or not re.fullmatch("treasure_ex_[a-z0-9_]+", key) or key in items
                or not isinstance(gifts, list) or len(gifts) != 1 or not isinstance(gifts[0], dict)):
            raise ActivityError("灵石商品编号或奖品信息异常，请刷新")
        gift = gifts[0]
        name = gift.get("name")
        # 单价只取实时 point。商品编号里的数字可能不是现价。
        cost = _number(row, "point")
        used, limit = _number(row, "userPickedCount"), _number(row, "userLimit")
        stock = _number(row, "totalLimit") - _number(row, "totalPickedCount")
        if (not isinstance(name, str) or not name.strip() or not name.isprintable() or len(name) > 100
                or _number(gift, "num") != 1 or cost == 0 or limit == 0
                or any(type(row.get(flag)) is not bool for flag in
                       ("totalLimitReached", "userLimitReached", "canRedeem"))):
            raise ActivityError("灵石奖品、价格或可兑换状态不明确，请刷新")
        if row["totalLimitReached"] or stock <= 0:
            status = "已售罄"
            stock = 0
        elif row["userLimitReached"] or used >= limit:
            status = "已达限购"
        elif balance < cost:
            status = f"还差 {cost - balance:,}"
        else:
            status = "可兑换" if row["canRedeem"] else "暂不可兑"
        items[key] = StoneReward(key, name, cost, used, limit, stock, status)
    return balance, items


def query_shop(http, session):
    return _shop(Treasure(http, session))


def redeem_stone(http, directory, session, item, balance):
    """手动兑换一件。只提交一次，回查个人已兑件数和余额，库存以提交前为准。"""
    current = read_json(directory / "session.json")
    fields = (*ROLE_FIELDS, "roleName", "serverName")
    if (not isinstance(current, dict) or current.get("roleConfirmed") is not True
            or session.get("roleConfirmed") is not True
            or any(not session.get(k) or current.get(k) != session[k] for k in fields)):
        raise ActivityError("账户或角色已变化，未提交，请重新打开兑换窗口")
    if not item.available or type(balance) is not int or balance < item.cost:
        raise ActivityError("当前商品不可兑换，请刷新")
    client = Treasure(http, current)
    before, catalog = _shop(client)
    actual = catalog.get(item.key)
    if (before != balance or not actual or not actual.available
            or (item.name, item.cost, item.used, item.limit) != (actual.name, actual.cost, actual.used, actual.limit)):
        raise ActivityError("余额、商品或限购状态已变化，未提交，请刷新后重新选择")
    try:
        client.call("exchange", rewardId=item.key)
        after, catalog = _shop(client)
        updated = catalog.get(item.key)
        if updated and updated.used == item.used + 1 and after == balance - item.cost:
            return after
    except (ActivityError, OSError, ValueError) as error:
        raise ActivityError("兑换结果未确认，请先核对余额和领取记录，勿重复提交") from error
    raise ActivityError("未确认灵石扣减和兑换次数，请先核对领取记录，勿重复提交")
