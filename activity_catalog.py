"""桌面活动目录。统一按北京时间判断开放期。"""
from datetime import datetime
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo("Asia/Shanghai")
ACTIVITIES = {
    "chronicle": ("编年有礼与搭档奖励", "", "https://dzhu.qq.com/fe/dnf/calculation4.0/"),
    "phone": ("绑定手机月度领奖", "2029-03-31 23:59:59", "https://dnf.qq.com/cp/a20230817info/"),
    "wegame26": ("WeGame 福利嘉年华", "2026-12-23 23:59:59", "https://dnf.qq.com/cp/a20261102wegame/index.html"),
    "arena26": ("井盖杯挑战赛", "2026-12-27 23:59:59", "https://dnf.qq.com/cp/a20261126covers/index.html"),
    "festival26": ("官网嘉年华盛典", "2027-01-06 18:00:00", "https://dnf.qq.com/cp/celebration/index.html"),
    "guide26": ("嘉年华回流引导秘籍", "2027-04-23 23:59:59", "https://dnf.qq.com/cp/a20260107guide/"),
    "gbot26": ("神迹冒险家专属见面礼", "2026-12-29 23:59:59",
               "https://act.gbot.qq.com/gbot/act/a28ce67a73a8847e6ac715be7ae1b1a74/index.html"),
    "xinyue": ("心悦游戏特权专区", "",
               "https://act.xinyue.qq.com/act/a20231103dnf/index.html"),
    "daoju": ("道聚城每日聚豆签到", "",
              "https://daoju.qq.com/mall/judou.shtml?sBizCode=dnf"),
}

# 官方网页只供本人打开，不能加入领奖队列。
PORTALS = {
    "xinyue_festival": ("心悦嘉年华", "2026-12-23 23:59:59",
                        "https://act.xinyue.qq.com/tgclub/act/a6f3873f0b9f4413281172a59c288c8ec/index.html?closeTgclubTopBar=1"),
    "xinyue_cup": ("心悦赏光杯", "2026-12-25 23:59:59",
                   "https://act.xinyue.qq.com/tgclub/act/a7877647d51d64ca89201267262319f7c/index.html?closeTgclubTopBar=1"),
    "kazan": ("卡赞联动奖励", "2026-12-31 23:59:59",
              "https://kazan.qq.com/act/a20251210milestone/"),
    "start": ("DNF × START 云游戏", "",
              "https://my.start.qq.com/act/my_activity_v2/?group_id=7&act_id=320&ts=2026072310#/index"),
    "columns": ("DNF 助手专栏订阅", "",
                "https://dzhu.qq.com/fe/dnf/column-subscribtion/dz_share/dz_5gjp1z9o5igv/?share=1&subGameId=10014&fromSource=3&gameId=1006"),
}
STARTS = {
    "kazan": "2026-11-20 10:00:00",
    "wegame26": "2026-12-01 10:00:00",
    "arena26": "2026-11-26 10:00:00",
    "festival26": "2026-11-26 10:00:00",
    "guide26": "2026-11-26 00:00:00",
}
WEB_ACTIVITIES = frozenset(ACTIVITIES) - {"chronicle"}


def beijing_now():
    return datetime.now(BEIJING)


def _available(catalog, now):
    clock = now or beijing_now()
    if clock.tzinfo is not None:
        clock = clock.astimezone(BEIJING)
    stamp = clock.strftime("%Y-%m-%d %H:%M:%S")
    return {key: item for key, item in catalog.items()
            if STARTS.get(key, "") <= stamp and (not item[1] or stamp <= item[1])}


def available_activities(now=None):
    return _available(ACTIVITIES, now)


def available_portals(now=None):
    return _available(PORTALS, now)


def default_activities():
    return [key for key in available_activities() if key != "daoju"]


def custom_activity_catalog(now=None, rules=None):
    """自定义活动来自本地规则目录，按规则内的开始/截止时间判断开放期。"""
    if rules is None:
        from activity_rules import load_rules
        rules = load_rules()
    clock = now or beijing_now()
    if clock.tzinfo is not None:
        clock = clock.astimezone(BEIJING)
    stamp = clock.strftime("%Y-%m-%d %H:%M:%S")
    return {key: (rule["name"], rule["end"], rule["url"]) for key, rule in rules.items()
            if (not rule["start"] or rule["start"] <= stamp)
            and (not rule["end"] or stamp <= rule["end"])}


def available_all_activities(now=None):
    """内置活动与当前可用的自定义活动合集。"""
    result = dict(available_activities(now))
    result.update(custom_activity_catalog(now))
    return result
