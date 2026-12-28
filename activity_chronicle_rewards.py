"""编年有礼碎片。每次执行按当前账户的实时目录、余额和用户设置决定是否消费。"""
from time import sleep

from activity_http import ActivityError, ensure_success, run_step


DRAW_COST = 10
DRAW_ID = "lottery_0007"


def _number(value, minimum=0):
    if not str(value).isascii() or not str(value).isdigit() or int(value) < minimum:
        raise ActivityError("编年史碎片数量、等级或费用无效，请刷新活动目录")
    return int(value)


def _gifts(call, path):
    gifts = ensure_success(call("GET", path)).get("gifts")
    if not isinstance(gifts, list) or not all(isinstance(item, dict) for item in gifts):
        raise ActivityError("编年史奖励目录已变化，请在助手查看")
    return gifts


def query_fragment_catalog(call=None):
    """只读。只返回界面需要的字段，避免保存原始账户响应。"""
    if call is None:
        from peak_client import call

    top = ensure_success(call("POST", "/yoyo/dnf/getuseractivitytopinfo")).get("data")
    if not isinstance(top, dict) or top.get("isClose", False) not in (False, "0", "false"):
        raise ActivityError("当前编年史未开放或账户状态未知，请在助手核实")
    points, level = _number(top.get("point")), _number(top.get("level"))
    items = {}
    for gift in _gifts(call, "/peak/list/exchange"):
        key, name = gift.get("sLbcode") or gift.get("sLbCode"), gift.get("sName")
        if not isinstance(key, str) or not key or key in items or not isinstance(name, str) or not name.strip():
            raise ActivityError("兑换道具编号或名称无效，请刷新活动目录")
        items[key] = {
            "id": key, "name": name.strip(), "cost": _number(gift.get("iCard"), 1),
            "level": _number(gift.get("iLevel")), "limit": _number(gift.get("iNum")),
            "used": _number(gift.get("usedNum")),
            "locked": gift.get("isLock") not in (0, "0") or bool(gift.get("SubGifts")),
        }
    return {"points": points, "level": level, "items": list(items.values())}


def _exchange(call, catalog, rewards, reserve, before_submit):
    item = next((row for row in catalog["items"] if row["id"] == rewards["fragment_item"]), None)
    if (not item or rewards.get("fragment_cost", item["cost"]) != item["cost"]
            or rewards.get("fragment_name", item["name"]) != item["name"]):
        raise ActivityError("道具已下架或价格变化，请右键账户，在“授权与奖励”中重新选择碎片兑换商品")
    if item["locked"] or catalog["level"] < item["level"]:
        raise ActivityError("道具尚未解锁或需手动选择，请在助手核实")
    if item["used"] >= item["limit"]:
        if rewards.get("fragment_draws"):
            print(f"「{item['name']}」已达兑换上限。", flush=True)
            return catalog
        raise ActivityError("该道具已达兑换上限，请刷新奖励目录")
    if catalog["points"] - reserve < item["cost"]:
        raise ActivityError(f"当前有 {catalog['points']} 个碎片，兑换需要 {item['cost']} 个，需保留 {reserve} 个，未提交")

    if before_submit:
        before_submit()
    ensure_success(call("GET", "/peak/send/exchange", {
        "exNum": "1", "iCard": str(item["cost"]), "amsid": item["id"],
        "iNum": str(item["limit"]), "isLock": "0",
    }))
    updated = query_fragment_catalog(call)
    after = next((row for row in updated["items"] if row["id"] == item["id"]), None)
    if (not after or after["used"] != item["used"] + 1
            or updated["points"] != catalog["points"] - item["cost"]):
        raise ActivityError("未确认兑换后的次数和余额，已停止后续消费，请到助手核对记录")
    print(f"已兑换「{item['name']}」×1，剩余 {updated['points']} 个碎片。", flush=True)
    return updated


def _draw(call, catalog, count, reserve, before_submit):
    if catalog["points"] - reserve < count * DRAW_COST:
        raise ActivityError(f"剩余 {catalog['points']} 个碎片，抽奖需 {count * DRAW_COST} 个，需保留 {reserve} 个，未开始抽奖")
    pool = _gifts(call, "/peak/lottery/receive")
    if (not any(item.get("sLbCode") == DRAW_ID for item in pool)
            or any(_number(item.get("iCard")) != DRAW_COST for item in pool)):
        raise ActivityError("未确认本期编年史奖池或单次费用，已跳过抽奖")
    for index in range(count):
        if index:
            sleep(2)
        if before_submit:
            before_submit()
        result = ensure_success(call("GET", "/peak/send/lottery", {"amsid": DRAW_ID, "iCard": str(DRAW_COST)}))
        if (not result.get("giftName") or _number(result.get("money")) != catalog["points"]
                or _number(result.get("value")) != catalog["points"] - DRAW_COST):
            raise ActivityError("抽奖结果或碎片扣减未确认，已停止，请到助手核对记录")
        catalog["points"] -= DRAW_COST
        print(f"碎片抽奖 {index + 1}/{count} 获得「{result['giftName']}」，剩余 {catalog['points']} 个碎片。", flush=True)


def run_fragment_rewards(summary, rewards, check_only=False, *, call=None, reserve=0, before_submit=None):
    """只读检查可刷新目录。实领优先兑换，结果不确定时停止，不重试扣费请求。"""
    item, draws = rewards.get("fragment_item", ""), rewards.get("fragment_draws", 0)
    if summary.get("auth_expired") or (not check_only and not item and not draws):
        return
    if call is None:
        from peak_client import call

    catalog = run_step(summary, "查询编年史碎片与兑换目录", lambda: query_fragment_catalog(call))
    if catalog is None:
        return
    summary["fragment_catalog"] = catalog
    print(f"编年史 {catalog['level']} 级，可用碎片 {catalog['points']} 个。", flush=True)
    if check_only:
        return
    if type(draws) is not int or not 0 <= draws <= 100:
        raise ActivityError("编年史抽奖次数须为 0 至 100 的整数")
    if type(reserve) is not int or reserve < 0:
        raise ActivityError("需保留的碎片数量无效")
    if item:
        updated = run_step(summary, "编年史碎片兑换", lambda: _exchange(call, catalog, rewards, reserve, before_submit))
        if updated is None:
            return
        catalog = summary["fragment_catalog"] = updated
    if draws:
        run_step(summary, "编年史碎片抽奖", lambda: _draw(call, catalog, draws, reserve, before_submit))
