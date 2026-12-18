"""腾讯官网 IDE 活动，读取活动描述中的流程凭证和绑定信息。"""
from datetime import date
from urllib.parse import quote

from activity_binding import default_role, read_binding
from activity_catalog import beijing_now, available_activities
from activity_http import ActivityError, WebAuthError, ensure_success, require_cookie_identity, run_step


IDE_ACTIVITIES = {
    "phone": "3_Rsi2sk", "guide26": "80_yv5rVZ",
    "wegame26": "31_9oVm7r", "festival26": "59_25Jkod", "arena26": "17_N2NtZ9",
}

WEGAME_REWARDS = (
    ("嘉年华见面礼", "643238", "hold_total_welcome"),
    ("WeGame 登录", "643440", "hold_daily_loginCoin"),
    ("太初誓约", "643441", "hold_daily_taichuCopy"),
    ("推荐地下城", "643442", "hold_daily6_shenyuanCopy"),
    ("末世录", "643443", "hold_thursday6_moshiluCopy"),
    ("米歇尔", "643444", "hold_saturday6_mixieerCopy"),
    ("已分享奖励", "643445", "hold_daily_shareCopy"),
)
ARENA_TASKS = (
    ("登录游戏", "641388", "daily_task1"),
    ("在线 30 分钟", "641389", "daily_task2"),
    ("消耗 50 疲劳", "641390", "daily_task3"),
    ("参加决斗场", "641391", "daily_task4"),
    ("公平决斗场 10 次", "641400", "week_wtask1"),
    ("斗神决斗场 10 次", "641404", "week_wtask2"),
)
MILESTONES = (3, 6, 9, 12, 16, 20, 24, 28)


def unused(holds, key):
    hold = holds[key]
    return int(hold["iUsedNum"]) == 0 and int(hold.get("iLeftNum", 1)) > 0


class IdeActivity:
    def __init__(self, http, key, url, session, config):
        self.http, self.key, self.url = http, key, url
        self.session, self.config = session, config
        self.cookie = config.get("web_cookie", "")
        require_cookie_identity(self.cookie, session["uin"])
        self.description = http.json("GET", f"https://comm.ams.game.qq.com/ide/page/{IDE_ACTIVITIES[key]}")

        gateway = self.description.get("sIdeUrl", "comm.ams.game.qq.com/ide/")
        if gateway not in ("comm.ams.game.qq.com/ide/", "x6m5.ams.game.qq.com/ide/"):
            raise ActivityError("官网活动服务地址已变化，请更新程序")
        self.endpoint = "https://" + gateway

    def call(self, flow, **extra):
        if getattr(self, "summary", {}).get("web_auth_expired"):
            raise WebAuthError("网页授权已过期，已停止官网领奖")
        if self.key not in available_activities():
            raise ActivityError("活动未开始或已截止")
        descriptor = self.description.get("flows", {}).get(str(flow))
        if not descriptor or not descriptor.get("sIdeToken"):
            raise ActivityError("活动流程已变更，请更新程序")
        payload = {"iChartId": str(flow), "iSubChartId": str(flow),
                   "sIdeToken": descriptor["sIdeToken"], "e_code": "0", "g_code": "0",
                   "eas_url": quote(self.url, safe=""), **extra}
        try:
            response = self.http.json("POST", self.endpoint, data=payload,
                                      headers={"Cookie": self.cookie, "Referer": self.url})
            data = response.get("jData")
            if data is None and isinstance(response.get("details"), dict):
                data = response["details"].get("jData")
            if not isinstance(data, dict):
                raise ActivityError("官网未返回活动结果，请到官方页面核实")
            return ensure_success(data)
        except ActivityError as error:
            if error.code == "101":
                raise WebAuthError("网页登录授权已失效，请在活动配置中扫码授权后重试", error.code) from error
            raise

    def binding_config(self):
        binding = next((item for item in self.description.get("default_tpls", []) if item.get("tpl") == "bind_area"), None)
        if not binding:
            raise ActivityError("未找到活动角色绑定配置")
        return binding

    def query_binding(self):
        data = self.call(self.binding_config()["query_map_id"], query="true")
        return read_binding(data, self.session["uin"])

    def check_role(self, check_only):
        current = self.query_binding()
        if current or check_only:
            return current or "首次领奖时自动绑定"
        flow = self.binding_config().get("bind_map_id")
        if not flow:
            raise ActivityError("官方活动暂不支持自动绑定")
        role = default_role(self.http, self.session, self.cookie)
        self.call(flow, query="false", **role)
        confirmed = self.query_binding()
        if confirmed != (role["sArea"], role["sRoleId"]):
            raise ActivityError("官网未确认绑定到助手角色，本次跳过领奖")
        print("已自动绑定助手角色。", flush=True)
        return confirmed

    def run(self, summary, check_only):
        label = "检查领奖角色" if check_only else "确认领奖角色"
        if run_step(summary, label, lambda: self.check_role(check_only)) is None:
            return
        summary["web_verified"] = True
        if check_only:
            return
        self.summary = summary
        if self.key == "phone":
            value = self.call("414203")
            if int(value["bindFlag"]) != 0:
                raise ActivityError("尚未绑定手机，请在官方页面完成绑定")
            if int(value["isGetReward"]) == 0:
                self.step("领取首次绑定奖励", "415395")
            if int(value["isMonthDo"]) == 0:
                self.step("领取本月积分", "415262")
        elif self.key == "guide26":
            if int(self.call("553420")["sHoldGift"]) > 0:
                self.step("回流指引礼包", "553424")
        elif self.key == "wegame26":
            holds = self.call("643228")["jHolds"]
            for name, flow, key in WEGAME_REWARDS:
                if unused(holds, key):
                    self.step(name, flow)
            if self.config["lottery"] and int(holds["hold_daily_lottery"]["iLeftNum"]) > 0:
                self.step("WeGame 每日免费抽奖", "643245")
        elif self.key == "festival26":
            self.festival()
        elif self.key == "arena26":
            self.arena()

    def step(self, name, flow, **extra):
        if self.summary.get("web_auth_expired"):
            return None
        return run_step(self.summary, name, lambda: self.call(flow, **extra))

    def festival(self):
        state = self.call("646565")["result"]
        changed = False
        if state["sGreetingStatus"] != "claimed":
            self.step("盛典见面礼", "646566")
        if state["sDailyAbyssStatus"] == "claimable":
            changed = self.step("每日活跃奖励", "646567") is not None
        for task in state.get("recoveryList", []):
            key = task["sTaskKey"]
            flow = {"recovery1": "646569", "recovery2": "646570"}.get(key)
            if flow and task["sStatus"] == "claimable":
                if self.step("已完成的补签任务", flow, sTaskKey=key) is not None:
                    changed = True
        if self.config["lottery"]:
            if changed:
                state = self.call("646565")["result"]
            chances = min(30, int(state["iLotteryChance"]))
            for index in range(chances):
                if self.step(f"盛典免费抽奖 {index + 1}", "646568") is None:
                    break
            if chances > 0:
                state = self.call("646565")["result"]
        for required, gift in zip(MILESTONES, state["cumulativeList"]):
            level = int(gift.get("sLevelKey", required))
            if level in MILESTONES and gift["sStatus"] == "claimable":
                self.step(f"累计抽奖 {level} 次", "646571", sLevelKey=str(level))

    def arena(self):
        now = beijing_now()
        state = self.call("640157")
        holds = state["jHolds"]
        if now.strftime("%Y-%m-%d") <= "2026-12-20":
            # 第一周从周四开始，后续每周一刷新。
            week = 1 + (now.date() - date(2026, 11, 23)).days // 7
            if unused(holds, f"total_all_reward_{week}"):
                self.step(f"第 {week} 周见面礼", "641383", rewardId=str(week))
            for title, flow, key in ARENA_TASKS:
                if unused(holds, key):
                    self.step(title, flow)
            for number, title, flow in ((3, "公平决斗场", "641407"), (4, "斗神决斗场", "641445")):
                if min(int(holds[k]["iLeftNum"]) for k in ("week_wtask_dedup", f"week_wtask{number}")) > 0:
                    self.step(title + "获胜 5 次", flow)
            state = self.call("640157")
            holds = state["jHolds"]
        if now.strftime("%Y-%m-%d %H:%M:%S") >= "2026-12-24 10:00:00" and unused(holds, "total_rank_reward"):
            self.step("排名奖励", "641385")
        members = max(1, len(state.get("teamList") or []))
        unlocked = min(30, members * 10, int(state["totalUexp"]) // 1000)
        for level in range(1, unlocked + 1):
            if unused(holds, f"total_lv_{level}"):
                flow = ("641815", "645858", "645861")[(level - 1) // 10]
                self.step(f"战令 {level} 级", flow, rewardId=str(level))
