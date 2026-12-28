"""腾讯官网 IDE 活动，读取活动描述中的流程凭证和绑定信息。"""
from random import randint
from urllib.parse import quote

import requests

from activity_binding import default_role, read_binding
from activity_catalog import ACTIVITIES, available_activities
from activity_http import (ActivityError, WebAuthError, ensure_success, has_web_grant,
                           require_cookie_identity, run_step, web_cookie_header)
from desktop_storage import atomic_write


IDE_ACTIVITIES = {
    "phone": "3_Rsi2sk", "guide26": "80_yv5rVZ",
    "dxl26": "44_zQuvGz",
    "festival26": "59_25Jkod",
}

DXL_VOLUMES = {"chronicle": "编年史", "his1": "沉睡中", "his2": "飞升行",
               "peo1": "雅罗", "peo2": "明渊", "peo3": "守虚翁"}
DXL_REWARDS = {"base": "初入仙途", "three": "参悟三卷", "six": "六卷参透", "quiz": "测一测本命法宝"}

MILESTONES = (3, 6, 9, 12, 16, 20, 24, 28)


def visit_guide():
    """只加载盛典指定的公开网页，不向页面发送账户凭据或执行回流领奖。"""
    url = ACTIVITIES["guide26"][2]
    response = requests.get(url, timeout=15, allow_redirects=False)
    if response.status_code != 200 or b"/cp/a20260107guide/" not in response.content:
        raise ActivityError("未能加载回流引导秘籍，请稍后重试")


def recovery_status(state, key):
    return next((item["sStatus"] for item in state.get("recoveryList", [])
                 if item["sTaskKey"] == key), None)


def _already_received(reply):
    message = str(reply.get("sMsg") or reply.get("msg") or "") if isinstance(reply, dict) else ""
    return any(word in message for word in ("已领", "已经领", "重复领取"))


def _confirmed(reply):
    if not isinstance(reply, dict):
        return False
    message = str(reply.get("sMsg") or reply.get("msg") or "")
    if _already_received(reply) or any(word in message for word in ("失败", "未满足", "不可领取", "不足", "未达成")):
        return False
    if "iRet" in reply:
        return str(reply["iRet"]) in ("0", "200")
    return isinstance(reply.get("result"), dict) and str(reply["result"].get("iLotteryChance")).isdecimal()


class IdeActivity:
    def __init__(self, http, key, url, session, config, directory=None):
        self.http, self.key, self.url = http, key, url
        self.directory = directory
        self.session, self.config = session, config
        self.cookie = config.get("web_cookie", "")
        self.values = require_cookie_identity(self.cookie, session["uin"])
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
        if has_web_grant(self.values) and self.values.get("access_token"):
            payload["needGopenid"] = "1"
            payload["isPreengage"] = "1"
        try:
            response = self.http.json("POST", self.endpoint, data=payload,
                                      min_interval=3 if self.key == "dxl26" else 2,
                                      headers={"Cookie": web_cookie_header(self.cookie, self.values),
                                               "Referer": self.url})
            data = response.get("jData")
            if data is None and isinstance(response.get("details"), dict):
                data = response["details"].get("jData")
            if not isinstance(data, dict):
                raise ActivityError("官网未返回活动结果，请到官方页面核实")
            return ensure_success(data)
        except ActivityError as error:
            if error.code == "101":
                raise WebAuthError("网页登录授权已失效，请点击“补齐授权”更新官网授权后重试", error.code) from error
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
        self._execute(recover=False)

    def recover(self, summary):
        """补领只读当前资格并领取免费奖励，不绑定、浏览、抽奖或兑换。"""
        self.summary = summary
        if self.stopped():
            return
        if not self.query_binding():
            raise ActivityError("活动尚未绑定角色，请先在官网确认绑定或正常执行一次活动")
        summary["web_verified"] = True
        self._execute(recover=True)

    def _execute(self, *, recover):
        if self.key == "phone":
            self.phone(recover)
        elif self.key == "guide26":
            state = self.call("553420")
            if not recover and int(state.get("sLook") or 0) > 0:
                state = run_step(self.summary, "浏览回流引导秘籍并回查", self.visit_and_recheck)
                if state is None:
                    return
            if str(state.get("sHoldGift")).isdecimal() and int(state["sHoldGift"]) > 0:
                self.reward("回流指引礼包", "553424")
        elif self.key == "festival26":
            self.festival(recover)
        elif self.key == "dxl26":
            self.dxl(recover)

    def _phone_state(self, value=None):
        if value is None:
            value = self.call("414203")
        if str(value.get("bindFlag")) != "0":
            raise ActivityError("尚未绑定手机，请在官方页面完成绑定")
        points = str(value.get("iIntegral"))
        if not points.isdecimal() or not 0 <= int(points) <= 6:
            raise ActivityError("未确认手机积分余额，请先到官网核实")
        self.summary.setdefault("assets", {})["phone_points"] = int(points)
        return value

    def phone(self, recover):
        value = self._phone_state()
        submitted = {}
        if str(value.get("isGetReward")) == "0":
            name = "领取首次绑定奖励"
            submitted["isGetReward"] = name, self.step(name, "415395")
        if self.stopped():
            return
        before = int(value["iIntegral"])
        if str(value.get("isMonthDo")) == "0":
            if before == 6:
                from activity_auto_rewards import has_auto_reward
                self.summary["needs_recovery"] = True
                if recover or not self.directory or not has_auto_reward(self.directory, "phone"):
                    self.pending("手机积分已满 6 分，请右键账户，在“授权与奖励”中点“积分兑换”。确认兑换成功后将自动补领本月积分")
            else:
                name = "领取本月积分"
                submitted["isMonthDo"] = name, self.step(name, "415262")
        if not submitted or self.stopped():
            return
        last = next(reversed(submitted.values()))[1]
        # 一般领奖回包只含结果码。若常规流程的最后回包已带完整当前状态，可直接校验。
        if not recover and isinstance(last, dict) and {"bindFlag", "iIntegral", "isGetReward", "isMonthDo"} <= last.keys():
            updated = self._phone_state(last)
        else:
            updated = self._phone_state()
        for field, (name, reply) in submitted.items():
            received = str(updated.get(field)) == "1"
            if field == "isMonthDo":
                received = received and int(updated["iIntegral"]) == before + 1
            if received and reply is not None and not _already_received(reply):
                self.receipt(name)
            elif not received:
                if str(updated.get(field)) == "0":
                    self.summary["needs_recovery"] = True
                self.pending(f"{name}尚未确认，请先到官网查看记录")

    def dxl_state(self):
        data = self.call("657926")
        state = data.get("result", data)
        if not isinstance(state, dict) or "claims" not in state or "read" not in state:
            raise ActivityError("未能确认登仙录进度，请稍后重试")
        progress = {}
        for key in ("claims", "read", "dots", "quiz"):
            values = state.get(key, {})
            if values == [] or (key == "quiz" and values is None):
                values = {}
            if not isinstance(values, dict):
                raise ActivityError("登仙录进度格式已变化，请到官网核实")
            if key == "quiz":
                progress[key] = values
            else:
                if key == "claims" and any(flag not in (0, 1, "0", "1", "true", "false")
                                             for name, flag in values.items() if name in DXL_REWARDS):
                    raise ActivityError("无法确认登仙录奖励领取状态，请到官网核实")
                progress[key] = {name for name, done in values.items() if done in (1, "1", "true")}
        return progress

    def dxl_quiz(self, quiz):
        # 官网手气速测在本地等概率抽取。已有结果沿用原图，保存成功后才登记。
        number = int(quiz.get("imageIndex") or 0)
        if not 1 <= number <= 19:
            number = randint(1, 19)
        url = f"https://game.gtimg.cn/images/dnf/cp/a20261218dxl/poster/{number:02d}.png"
        response = requests.get(url, timeout=15, allow_redirects=False)
        if response.status_code != 200 or not response.content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ActivityError("法宝图下载失败，请稍后重试或在官网保存图片")
        atomic_write(self.directory / "登仙录本命法宝.png", response.content)
        return self.call("659279", itemid=number)

    def dxl(self, recover=False):
        state = self.dxl_state()
        claims = state["claims"]
        if DXL_REWARDS.keys() <= claims:
            self.summary.setdefault("completed_rewards", {})["dxl26"] = True
            print("登仙录四项奖励均已领取。", flush=True)
            return

        read = state["read"]
        if not recover and "six" not in claims and DXL_VOLUMES.keys() - read:
            if "chronicle" not in read:
                for number in range(1, 8):
                    if str(number) not in state["dots"]:
                        self.step(f"编年史节点 {number}/7", "659577", itemid=number)
            for key, name in DXL_VOLUMES.items():
                if key not in read:
                    self.step(f"参悟《{name}》", "657928", sVolumeKey=key)
            if self.stopped():
                return
            state = self.dxl_state()
            claims = state["claims"]

        quiz = state["quiz"]
        shared = quiz.get("shared") in (1, "1", "true")
        if recover:
            shared = shared or quiz.get("drawn") in (1, "1", "true")
        elif "quiz" not in claims and not shared:
            shared = run_step(self.summary, "测算并保存本命法宝图", lambda: self.dxl_quiz(quiz)) is not None
        total = len(DXL_VOLUMES.keys() & state["read"])
        ready = {"base": True, "three": total >= 3, "six": total == 6, "quiz": shared}
        submitted = set()
        eligible = {key for key in ready if ready[key]} - claims
        for key, name in DXL_REWARDS.items():
            if key in eligible:
                reply = self.step(f"修行奖励 · {name}", "657936", sRewardKey=key)
                if reply is not None and not _already_received(reply):
                    submitted.add(key)
        if self.stopped():
            return
        confirmed = claims
        if eligible:
            confirmed = self.dxl_state()["claims"]
            for key, name in DXL_REWARDS.items():
                if key in submitted and key in confirmed:
                    self.receipt(f"修行奖励 · {name}")
            missing = [name for key, name in DXL_REWARDS.items() if key in submitted - confirmed]
            if missing:
                self.pending("登仙录尚未确认领取「" + "、".join(missing) + "」，请先核对官网记录")
        complete = DXL_REWARDS.keys() <= confirmed
        self.summary.setdefault("completed_rewards", {})["dxl26"] = complete
        if not complete:
            self.summary["needs_recovery"] = True
        if not recover and "six" not in confirmed and total < 6:
            self.pending(f"官网已确认参悟 {total}/6 卷，请稍后重试或在官网查看未完成的卷")

    def receipt(self, name):
        self.summary.setdefault("receipts", []).append(name)

    def stopped(self):
        return self.summary.get("web_auth_expired") or self.summary.get("rate_limited")

    def reward(self, name, flow, **extra):
        reply = self.step(name, flow, **extra)
        if _confirmed(reply):
            self.receipt(name)
        elif not self.stopped() and not _already_received(reply) and flow in ("553424", "646567", "646571"):
            self.summary["needs_recovery"] = True
        return reply

    def pending(self, message):
        self.summary["pending"].append(message)
        print(message, flush=True)

    def step(self, name, flow, **extra):
        if self.stopped():
            return None
        return run_step(self.summary, name, lambda: self.call(flow, **extra))

    def visit_and_recheck(self):
        visit_guide()
        if self.key == "guide26":
            self.call("553425")
            updated = self.call("553420")
            if int(updated.get("sLook") or 0) > 0:
                raise ActivityError("官网尚未确认秘籍浏览，请稍后重试")
            return updated
        self.call("647482")
        updated = self.call("646565")["result"]
        if not isinstance(updated, dict) or not isinstance(updated.get("recoveryList"), list):
            raise ActivityError("未能回查网页补签状态，请稍后重试")
        if recovery_status(updated, "recovery2") not in ("claimed", "claimable"):
            self.pending("官网尚未确认网页补签，请稍后再查")
        return updated

    def claim_recovery(self, state, key, flow):
        """补签只提交一次。响应不明确时用初始化查询核实领取状态。"""
        try:
            reply = self.call(flow, sTaskKey=key)
        except WebAuthError:
            raise
        except ActivityError as error:
            if key == "recovery1" and error.code == "2003":
                raise ActivityError("官网尚未确认阅读资格（2003）。请用同一 QQ 在 DNF 助手打开一篇资讯，"
                                    "再单独执行官网嘉年华盛典", 2003) from error
            if error.code is not None:
                raise
        except (requests.RequestException, OSError, ValueError):
            pass
        else:
            if _already_received(reply):
                return "claimed"
            if _confirmed(reply):
                return True

        try:
            updated = self.call("646565").get("result")
        except WebAuthError:
            raise
        except (ActivityError, requests.RequestException, OSError, ValueError) as error:
            raise ActivityError("补签结果回查失败，本次未重复提交，请稍后在活动页核实") from error
        if not isinstance(updated, dict) or recovery_status(updated, key) != "claimed":
            raise ActivityError("官网暂未确认补签结果，本次未重复提交，请稍后在活动页核实")
        state.update(updated)
        return "iLotteryChance" not in updated

    def festival(self, recover=False):
        state = self.call("646565")["result"]
        changed = False
        if not recover and state["sGreetingStatus"] != "claimed":
            self.reward("盛典见面礼", "646566")
        if self.stopped():
            return
        if state.get("sDailyAbyssStatus") == "claimable":
            changed = self.reward("每日活跃奖励", "646567") is not None
        elif state.get("sDailyAbyssStatus") == "to_complete":
            self.summary["needs_recovery"] = True
        if self.stopped():
            return
        if not recover and recovery_status(state, "recovery2") == "to_complete":
            updated = run_step(self.summary, "访问补签指定网页并回查", self.visit_and_recheck)
            if updated is not None:
                state = updated
        for key, flow, name in (("recovery2", "646570", "网页补签"),
                                ("recovery1", "646569", "助手资讯补签")):
            if self.stopped():
                return
            status = recovery_status(state, key)
            # 官网的资讯“去完成”和“领取”共用资格校验。网页任务仍须先完成浏览。
            if status == "claimable" or (not recover and key == "recovery1" and status == "to_complete"):
                refresh = run_step(self.summary, name, lambda: self.claim_recovery(state, key, flow))
                if refresh == "claimed":
                    continue
                if refresh is not None:
                    self.receipt(name)
                    changed = refresh
                elif not self.stopped():
                    self.summary["needs_recovery"] = True
            elif status == "to_complete":
                self.summary["needs_recovery"] = True
        if not recover and self.config["lottery"] and not self.stopped():
            if changed:
                state = self.call("646565")["result"]
            chances = min(30, int(state["iLotteryChance"]))
            for index in range(chances):
                if self.reward(f"盛典免费抽奖 {index + 1}", "646568") is None:
                    break
            if chances > 0 and not self.stopped():
                state = self.call("646565")["result"]
        seen = set()
        for required, gift in zip(MILESTONES, state.get("cumulativeList", [])):
            level = str(gift.get("sLevelKey", required))
            if not level.isdecimal() or int(level) not in MILESTONES or int(level) in seen:
                continue
            seen.add(int(level))
            total = state.get("iTotalLottery")
            if recover and total is not None and (not str(total).isdecimal() or int(total) < int(level)):
                continue
            if gift.get("sStatus") == "claimable":
                self.reward(f"累计抽奖 {level} 次", "646571", sLevelKey=level)
