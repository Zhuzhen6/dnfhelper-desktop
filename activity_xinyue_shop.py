"""心悦商品。目录来自上游，只有官网同时明确编号、名称、单价和币种才开放提交。"""
import re
from html.parser import HTMLParser

import requests

from activity_catalog import ACTIVITIES
from activity_http import ActivityError
from activity_xinyue import MEMBERS, NON_MEMBERS, _Xinyue, _number, draw_xinyue


# fzls/djc_helper 7fccf19 config_ui.py 的商品表。两份上游配置品名有出入时采用 UI 名称，
# 任何一项都需要官网实时核对。每个确认只提交一件，不做批量或失败重试。
COINS = {
    "130788": ("复活币礼盒（1个）", 1), "130819": ("华丽的徽章神秘礼盒", 28),
    "130820": ("神秘契约礼包", 10), "130821": ("装备提升礼盒", 30),
    "130822": ("抗疲劳秘药5", 10), "130823": ("抗疲劳秘药10", 20),
    "130824": ("抗疲劳秘药20*1", 40), "130825": ("抗疲劳秘药30*1", 60),
    "130826": ("物品栏扩展券", 150), "130827": ("高级装扮兑换券", 400),
    "130829": ("华丽的徽章自选礼盒", 150), "130831": ("升级券（50-109）", 100),
    "130832": ("金库升级工具", 400),
}
VIP_COINS = {
    "130833": "骑士贞德", "130956": "巫女桔梗", "130957": "女仆十六夜", "130958": "忍者千代火舞",
    "130959": "帅帅小木偶", "130960": "美美小木偶", "130961": "咕咕鸡", "131042": "铜色皮特兰猪",
    "131043": "霓裳仙子", "131044": "枯灵", "131045": "沙滩排球", "131046": "小柳树",
}
POINTS = {
    "131671": ("复活币礼盒*3", 8), "131695": ("神器符文自选礼盒", 8),
    "131696": ("装备品级调整箱礼盒（1个）", 10), "131697": ("神秘契约礼包（1天）", 20),
    "131698": ("装备提升礼盒", 10), "131699": ("华丽的徽章神秘礼盒", 20),
    "131708": ("抗疲劳秘药30*1", 30), "131709": ("升级券（50-109）", 50),
}
# 每行三个流程依次对应 VIP1、VIP2–3、VIP4–5。
VIP_POINTS = (
    ("腾龙光环", 330, ("132380", "133120", "133123")),
    ("星空射手光环", 330, ("133124", "133125", "133127")),
    ("星恋双鱼", 330, ("133128", "133131", "133133")),
    ("星愿天蝎", 330, ("133135", "133137", "133138")),
    ("天小蝎", 260, ("133139", "133141", "133142")),
    ("羊小咩", 260, ("133143", "133144", "133147")),
    ("牛小哞", 260, ("133148", "133149", "133150")),
    ("弓小弦", 260, ("133151", "133152", "133153")),
    ("甜小鱼", 360, ("133154", "133155", "133156")),
    ("星小双", 260, ("133157", "133158", "133159")),
    ("水小瓶", 260, ("133160", "133161", "133162")),
)
TITLES = (("133163", "最强战王"), ("133164", "最强战皇"), ("133165", "最强战神"))
UNITS = {"coins": "勇士币", "points": "成就点"}
BALANCE_FLOWS = {"coins": "131050", "points": "131049"}


def _goods(level):
    for flow, (label, cost) in COINS.items():
        yield "coins", flow, label, cost
    if level not in NON_MEMBERS:
        for flow, label in VIP_COINS.items():
            yield "coins", flow, label, 600
        for flow, (label, cost) in POINTS.items():
            yield "points", flow, label, cost
    if level in (3, 4, 5, 6, 7):
        tier = 0 if level == 3 else 1 if level <= 5 else 2
        for label, cost, flows in VIP_POINTS:
            yield "points", flows[tier], label, cost
        flow, label = TITLES[tier]
        yield "points", flow, label, 260


class _PublicPrices(HTMLParser):
    """只认同一商品元素上的明示流程编号和完整价签，不执行页面脚本或下载其他链接。"""
    def __init__(self):
        super().__init__()
        self.cards = {}
        self.current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        flow = attrs.get("data-flow-id") or attrs.get("data-flowid")
        if flow and re.fullmatch(r"\d{6}", flow):
            if self.current:
                self.cards[self.current[1]] = None
            self.current = (tag, flow, [])
            if "disabled" in attrs or attrs.get("aria-disabled") == "true":
                self.cards[flow] = None

    def handle_data(self, data):
        if self.current:
            self.current[2].append(data)

    def handle_endtag(self, tag):
        if self.current and self.current[0] == tag:
            _, flow, text = self.current
            self.current = None
            price = "".join("".join(text).split())
            self.cards[flow] = price if flow not in self.cards else None


def _public_prices(http):
    try:
        response = http.request("GET", ACTIVITIES["xinyue"][2])
        if response.is_redirect or response.status_code != 200:
            return {}
        parser = _PublicPrices()
        parser.feed(response.content.decode("utf-8-sig"))
        parser.close()
        return parser.cards
    except (ActivityError, requests.RequestException, OSError, ValueError):
        return {}


def _is_verified(prices, currency, flow, name, cost):
    price = prices.get(flow)
    unit = UNITS[currency]
    return price in (f"{name}{cost}{unit}", f"{name}{unit}：{cost}", f"{name}{cost}{unit}兑换")


def query_xinyue_choices(http, session, config, *, assets=None):
    from activity_rewards import Choice
    client = _Xinyue(http, session, config)
    client.bind_info()
    level = client.member()
    size = client.team_size()
    balances = client.balances()
    if assets is not None:
        assets.update(xinyue_coins=balances["coins"], xinyue_points=balances["points"],
                      xinyue_tickets=balances["tickets"], xinyue_level=MEMBERS[level], xinyue_team=size)
    info = (f"{MEMBERS[level]} · 队伍 {size}/2 人 · 成就点 {balances['points']} · "
            f"勇士币 {balances['coins']} · 抽奖券 {balances['tickets']} 张")
    choices = []
    if size == 2:
        choices.append(Choice("荣耀镖局抽奖", "draw", 1, "张抽奖券", min(30, balances["tickets"])))
    prices = _public_prices(http)
    for currency, flow, label, cost in _goods(level):
        verified = _is_verified(prices, currency, flow, label, cost)
        maximum = int(verified and balances[currency] >= cost)
        choices.append(Choice(label if verified else "参考 · " + label, f"{currency}:{flow}", cost,
                              UNITS[currency], maximum))
    if any(item.label.startswith("参考 · ") for item in choices):
        info += "\n参考价未核验，请到心悦官网兑换。"
    return info, choices, client.role_key()


def redeem_xinyue(http, session, config, choice, count, role, *, reserve=0, assets=None, before_submit=None):
    if not role or type(count) is not int or not 1 <= count <= choice.maximum:
        raise ActivityError("心悦角色或兑换数量无效")
    if choice.key == "draw":
        if (choice.cost, choice.label, choice.unit) != (1, "荣耀镖局抽奖", "张抽奖券"):
            raise ActivityError("心悦抽奖项目已变化，请重新确认")
        return draw_xinyue(http, session, config, count, role=role, reserve=reserve,
                           assets=assets, before_submit=before_submit)
    if type(reserve) is not int or reserve < 0 or count != 1:
        raise ActivityError("心悦保留数量无效或单次选择超出一件")
    client = _Xinyue(http, session, config)
    client.bind_info()
    if client.role_key() != role:
        raise ActivityError("心悦绑定角色已变化，未兑换")
    good = next((item for item in _goods(client.member()) if f"{item[0]}:{item[1]}" == choice.key), None)
    if good is None:
        raise ActivityError("商品不存在或会员资格已变化")
    currency, flow, label, cost = good
    unit = UNITS[currency]
    if ((choice.label, choice.cost, choice.unit) != (label, cost, unit)
            or not _is_verified(_public_prices(http), *good)):
        raise ActivityError("心悦官网商品或价格未核实，未提交兑换")
    balance_flow = BALANCE_FLOWS[currency]
    before = _number(client.request(balance_flow), "remain")
    if before < cost + reserve:
        raise ActivityError(f"{unit}不足或兑换后低于保留数量，未提交")
    if before_submit:
        before_submit()
    try:
        client.request(flow, 10)
        remaining = _number(client.request(balance_flow), "remain")
    except (ActivityError, requests.RequestException, OSError, ValueError) as error:
        raise ActivityError("心悦未确认兑换结果，请先在官网查看记录，勿重复提交") from error
    if assets is not None:
        assets[f"xinyue_{currency}"] = remaining
    if remaining != before - cost:
        raise ActivityError("心悦余额变化与商品价格不符，请在官网查看兑换记录，勿重复提交")
    return f"已兑换「{label}」，剩余 {remaining} {unit}"
