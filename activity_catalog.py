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
}
STARTS = {
    "wegame26": "2026-12-01 10:00:00",
    "arena26": "2026-11-26 10:00:00",
    "festival26": "2026-11-26 10:00:00",
    "guide26": "2026-11-26 00:00:00",
}
WEB_ACTIVITIES = frozenset(ACTIVITIES) - {"chronicle"}


def beijing_now():
    return datetime.now(BEIJING)


def available_activities(now=None):
    clock = now or beijing_now()
    if clock.tzinfo is not None:
        clock = clock.astimezone(BEIJING)
    stamp = clock.strftime("%Y-%m-%d %H:%M:%S")
    return {key: item for key, item in ACTIVITIES.items()
            if STARTS.get(key, "") <= stamp and (not item[1] or stamp <= item[1])}
