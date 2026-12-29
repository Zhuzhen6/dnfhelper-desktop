"""活动覆盖、独立授权和前置任务的离线回归。"""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from activity_catalog import ACTIVITIES, PORTALS, available_activities, available_portals
from activity_config import (default_config, load_config, save_account_authorization, save_config,
                             save_daoju_authorization, validate_config)
from activity_http import ActivityError
from activity_ide import IdeActivity
from activity_runner import run_activities
from activity_tasks import activity_task_rows
from desktop_overview import reminders
from desktop_storage import write_json


class ActivityBenefitTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.session = {"uin": "123456", "userId": "123", "token": "offline"}
        write_json(self.directory / "session.json", self.session)
        self.web = "uin=o123456; acctype=qc; openid=mockid; access_token=offline; appid=1105742785"
        self.local = "uin=o123456; skey=legacy"
        self.config = {**default_config(self.web), "enabled": ["gbot26", "xinyue", "daoju"]}
        save_config(self.directory, self.config)
        self.enterContext(patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 18)))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.send = self.enterContext(patch("activity_http.ActivityHttp.request"))
        self.send.return_value = self.response('{"ret":0,"data":"{\\"iRet\\":0}"}')

    @staticmethod
    def response(text):
        return Mock(is_redirect=False, text=text)

    def test_catalogs_and_dates(self):
        self.assertEqual(len(ACTIVITIES), 10)
        self.assertEqual(len(PORTALS), 4)
        self.assertEqual(len({row[2] for row in (*ACTIVITIES.values(), *PORTALS.values())}), 14)
        self.assertNotIn("dxl26", available_activities(datetime(2026, 12, 17, 23, 59, 59)))
        self.assertIn("dxl26", available_activities(datetime(2027, 1, 28, 23, 59, 59)))
        self.assertNotIn("dxl26", available_activities(datetime(2027, 1, 29)))
        self.assertEqual(set(default_config(self.web)["enabled"]), set(available_activities()))
        self.assertTrue(default_config(self.web)["lottery"])
        self.assertEqual(set(available_portals(datetime(2026, 12, 26))), {"columns", "start", "kazan", "xinyue_app"})
        self.assertNotIn("gbot26", available_activities(datetime(2026, 12, 30)))
        for key in PORTALS:
            with self.assertRaises(ValueError):
                validate_config({"enabled": [key]})
            with self.assertRaises(ActivityError):
                run_activities(self.directory, only=key)
        self.send.assert_not_called()

    def test_jianbao_uses_beijing_dates_and_original_link(self):
        self.assertNotIn("jianbao26", available_activities(datetime(2026, 12, 23, 23, 59, 59)))
        opened = available_activities(datetime(2026, 12, 24))
        self.assertEqual(list(opened).index("jianbao26"), list(opened).index("dxl26") + 1)
        self.assertEqual(opened["jianbao26"], (
            "登仙录·鉴宝", "2027-01-24 23:59:59",
            "https://dzhu.qq.com/fe/dnf/sword-campaign/dz_share/dz_hb0qwna1eshg/?share=1&gameId=10014&fromSource=3"))
        self.assertIn("jianbao26", available_activities(datetime(2027, 1, 24, 15, 59, 59, tzinfo=timezone.utc)))
        self.assertNotIn("jianbao26", available_activities(datetime(2027, 1, 24, 16, tzinfo=timezone.utc)))
        self.assertIn("dxl26", available_activities(datetime(2027, 1, 25)))

    @patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 24))
    def test_jianbao_plan_needs_no_website_and_respects_draw_switch(self, _clock):
        settings = default_config()
        self.assertIn("jianbao26", settings["enabled"])
        self.assertTrue(settings["jianbao_draw"])
        settings["enabled"] = ["jianbao26"]
        self.assertFalse(reminders(self.directory, self.session, {"web_auth_expired": True}, settings))
        labels = [row[0] for row in activity_task_rows(settings, {}, rules={})]
        self.assertEqual(len(labels), 10)  # 活动标题、四个领帖任务、快速抽奖和四档累计奖励
        self.assertIn("使用鉴宝帖快速抽奖", labels)
        self.assertIn("自动点赞明渊鉴宝动态并领帖", labels)
        settings["jianbao_draw"] = False
        labels.remove("使用鉴宝帖快速抽奖")
        self.assertEqual([row[0] for row in activity_task_rows(settings, {}, rules={})], labels)
        settings["jianbao_like"] = False
        self.assertIn("手动点赞后领帖", [row[0] for row in activity_task_rows(settings, {}, rules={})])

    def respond(self, method, url, **options):
        if url.endswith("GetBindRole"):
            return self.response('{"ret":0,"roles":[{"area_id":"1","role_id":"2"}]}')
        if "json" in options:
            flow = options["json"]["flow_id"]
            state = {"131053": {"value": 3}, "131111": {"num": 2}}
            return self.response(json.dumps({"ret": 0, "data": state.get(flow, {"remain": 1})}))
        if url.endswith("Usertask.php"):
            return self.response('{"ret":0,"data":{"list":{"day":[]},"chest_list":[]}}')
        if url.endswith("query_cloud_ticket"):
            return self.response('{"ret":0,"balance":{"28":5}}')
        if options["data"]["iFlowId"] == "153729":
            return self.response('{"flowRet":{"iRet":0,"sOutValue1":"1","sOutValue2":"0"}}')
        if options["data"]["iFlowId"] == "321961":
            return self.response('{"modRet":{"iRet":0,"jData":{"monthNum":0}}}')
        return self.response('{"ret":0}')

    def test_old_selection_drops_retired_activities_only(self):
        settings = {**self.config, "wegame_copy_date": "2026-12-21", "lottery": False,
                    "enabled": ["arena26", "phone", "wegame26", "custom_abcd12"],
                    "known": ["wegame26", "arena26", "phone", "chronicle", "daoju"]}
        write_json(self.directory / "activity_settings.json", settings)
        loaded = load_config(self.directory)
        self.assertEqual(loaded["enabled"], ["phone", "custom_abcd12"])
        self.assertEqual(loaded["known"], ["phone", "chronicle", "daoju"])
        self.assertNotIn("wegame_copy_date", loaded)
        self.assertFalse(loaded["lottery"])
        self.assertNotIn("forum", loaded["known"])
        self.assertNotIn("arena26", ACTIVITIES)
        self.assertNotIn("wegame26", ACTIVITIES)
        self.assertNotIn("xinyue_festival", PORTALS)
        self.assertNotIn("xinyue_cup", PORTALS)

    def test_independent_authorizations_and_read_only(self):
        with self.assertRaises(ActivityError):
            save_daoju_authorization(self.directory, "uin=o654321; skey=legacy")
        self.assertEqual(load_config(self.directory), self.config)
        save_daoju_authorization(self.directory, self.local)
        save_account_authorization(self.directory, self.web)
        updated = load_config(self.directory)
        self.assertEqual(updated["web_cookie"], self.web)
        self.assertEqual(updated["daoju_cookie"], self.local)
        self.assertEqual(updated["enabled"], self.config["enabled"])
        self.send.side_effect = self.respond
        self.assertEqual(run_activities(self.directory, check_only=True)["pending"], [])
        self.assertEqual(self.send.call_count, 4)
        self.assertEqual([c.kwargs["data"]["iFlowId"] for c in self.send.call_args_list[:2]], ["153729", "321961"])
        self.assertEqual(self.send.call_args_list[2].kwargs["params"]["optype"], "get_usertask_list")

    def test_legacy_deselection_survives_expiry(self):
        settings = {"version": 2, "web_cookie": self.web, "lottery": False,
                    "enabled": ["chronicle", "phone", "festival26", "guide26", "xinyue"]}
        write_json(self.directory / "activity_settings.json", settings)
        with patch("activity_catalog.beijing_now", return_value=datetime(2027, 1, 2)):
            loaded = load_config(self.directory)
        self.assertIn("daoju", loaded["known"])
        self.assertNotIn("daoju", loaded["enabled"])
        self.assertFalse(loaded["lottery"])

    def run_dxl(self, *states, check_only=False, expire_at=None):
        save_config(self.directory, {**self.config, "enabled": ["dxl26"]})
        snapshots = iter(states)
        self.calls = []

        def respond(method, url, **options):
            if method == "GET":
                self.assertEqual(url, "https://comm.ams.game.qq.com/ide/page/44_zQuvGz")
                flows = ("657929", "657926", "659577", "657928", "659279", "657936")
                return {"default_tpls": [{"tpl": "bind_area", "query_map_id": "657929"}],
                        "flows": {key: {"sIdeToken": "offline"} for key in flows}}
            self.assertEqual(options["min_interval"], 3)
            data = options["data"]
            self.calls.append(data)
            flow = data["iChartId"]
            if flow == expire_at:
                return {"jData": {"iRet": 101}}
            if flow == "657929":
                return {"jData": {"bindarea": {"Farea": "1", "FroleId": "2"}}}
            if flow == "657926":
                return {"details": {"jData": {"result": next(snapshots)}}}
            return {"jData": {"iRet": 0}}

        with patch("activity_http.ActivityHttp.json", side_effect=respond):
            return run_activities(self.directory, only="dxl26", check_only=check_only)

    @patch("activity_ide.randint", return_value=19)
    @patch("activity_ide.requests.get")
    def test_dxl_first_run_and_repeat(self, download, choose):
        image = b"\x89PNG\r\n\x1a\nfake"
        download.return_value = Mock(status_code=200, content=image)
        keys = ["chronicle", "his1", "his2", "peo1", "peo2", "peo3"]
        complete = {"read": dict.fromkeys(keys, True), "claims": {}}
        claimed = {**complete, "claims": dict.fromkeys(["base", "three", "six", "quiz"], 1)}
        result = self.run_dxl({"read": [], "claims": [], "quiz": None, "dots": []}, complete, claimed)
        self.assertFalse(result["pending"])
        self.assertEqual([c["iChartId"] for c in self.calls],
                         ["657929", "657926"] + ["659577"] * 7 + ["657928"] * 6
                         + ["657926", "659279"] + ["657936"] * 4 + ["657926"])
        self.assertEqual([c["itemid"] for c in self.calls if "itemid" in c], [*range(1, 8), 19])
        self.assertEqual([c["sVolumeKey"] for c in self.calls if "sVolumeKey" in c], keys)
        rewards = ["base", "three", "six", "quiz"]
        self.assertEqual([c["sRewardKey"] for c in self.calls if "sRewardKey" in c], rewards)
        self.assertEqual((self.directory / "登仙录本命法宝.png").read_bytes(), image)
        self.assertTrue(download.call_args.args[0].endswith("/19.png"))
        self.assertFalse(self.run_dxl(claimed)["pending"])
        self.assertEqual(len(self.calls), 2)
        choose.assert_called_once_with(1, 19)
        download.assert_called_once()

    def test_dxl_partial_progress_and_existing_quiz(self):
        state = {"dots": {"1": True}, "read": {"his1": 1, "his2": "1", "peo1": "0"},
                 "claims": {"base": True}, "quiz": {"shared": True}}
        updated = {**state, "read": {**state["read"], "peo2": True}}
        result = self.run_dxl(state, updated, {**updated, "claims": {"base": 1, "three": 1, "quiz": 1}})
        self.assertIn("3/6", str(result["pending"]))
        self.assertEqual([c["itemid"] for c in self.calls if "itemid" in c], list(range(2, 8)))
        self.assertEqual([c["sVolumeKey"] for c in self.calls if "sVolumeKey" in c],
                         ["chronicle", "peo1", "peo2", "peo3"])
        self.assertEqual([c["sRewardKey"] for c in self.calls if "sRewardKey" in c], ["three", "quiz"])

    @patch("activity_ide.requests.get", return_value=Mock(status_code=503))
    def test_dxl_failed_poster_keeps_independent_reward(self, download):
        result = self.run_dxl({"read": {}, "claims": {"six": 1, "three": 1}, "quiz": {"imageIndex": 2}},
                              {"read": {}, "claims": {"base": 1, "six": 1, "three": 1}})
        self.assertIn("法宝图下载失败", str(result["pending"]))
        self.assertTrue(download.call_args.args[0].endswith("/02.png"))
        self.assertFalse((self.directory / "登仙录本命法宝.png").exists())
        self.assertEqual([c["iChartId"] for c in self.calls], ["657929", "657926", "657936", "657926"])
        self.assertEqual(self.calls[-2]["sRewardKey"], "base")

    def test_dxl_unconfirmed_claim_is_pending_and_never_retried(self):
        state = {"read": {}, "claims": {"base": 1, "three": 1, "six": 1}, "quiz": {"shared": True}}
        result = self.run_dxl(state, state)
        self.assertIn("尚未确认领取", str(result["pending"]))
        self.assertEqual([c["sRewardKey"] for c in self.calls if "sRewardKey" in c], ["quiz"])

    def test_dxl_read_only_and_unconfirmed_progress(self):
        self.assertFalse(self.run_dxl(check_only=True)["pending"])
        self.assertEqual([c["iChartId"] for c in self.calls], ["657929"])
        for state in ({}, {"claims": {}, "read": "unknown"}):
            self.assertTrue(self.run_dxl(state)["pending"])
            self.assertEqual(len(self.calls), 2)

    def test_dxl_expired_authorization_stops_before_quiz_and_rewards(self):
        result = self.run_dxl({"read": {}, "claims": {}}, expire_at="659577")
        self.assertTrue(result["web_auth_expired"])
        self.assertEqual([c["iChartId"] for c in self.calls], ["657929", "657926", "659577"])
        self.assertEqual(len(result["pending"]), 1)

    def test_run_three_activities_and_tasks(self):
        save_daoju_authorization(self.directory, self.local)
        self.send.side_effect = self.respond
        result = run_activities(self.directory)
        self.assertFalse(result["pending"])
        calls = [c.kwargs for c in self.send.call_args_list]
        flows = [c["json"]["flow_id"] for c in calls if "flow_id" in c.get("json", {})]
        self.assertEqual(flows[:4], ["506461", "506464", "506645", "506646"])
        self.assertEqual(flows[4:10], ["131053", "131111", "130233", "131143", "130742", "130746"])
        self.assertEqual([c["data"]["iFlowId"] for c in calls if c.get("data")],
                         ["153729", "324410", "321961"])
        for c in calls:
            if "json" in c:
                self.assertNotIn("Cookie", c["headers"])
                self.assertEqual(c["headers"]["T-APPID"], "1105742785")
            else:
                self.assertNotIn("T-ACCESS-TOKEN", c["headers"])
        self.assertNotIn("offline", str(result))
        self.assertNotIn("legacy", str(result))
        self.assertIn("累计签到与全勤奖", [r[0] for r in activity_task_rows(self.config, {})])
        self.assertEqual(len(result["activities"]), 3)

    def test_daoju_requires_separate_grant_without_blocking_other_activities(self):
        self.send.side_effect = self.respond
        result = run_activities(self.directory)
        self.assertEqual(len(result["pending"]), 1)
        self.assertIn("道聚城授权", result["pending"][0])
        self.assertNotIn("web_auth_expired", result)

    def test_ceiba_nested_error_stops_only_current_activity(self):
        def respond(method, url, **options):
            if options["json"].get("act_id") == "30404":
                return self.response('{"ret":0,"data":{"iRet":401}}')
            return self.respond(method, url, **options)
        self.send.side_effect = respond
        save_config(self.directory, {**self.config, "enabled": ["gbot26", "xinyue"]})
        result = run_activities(self.directory)
        self.assertTrue(self.send.call_args_list[1].args[1].endswith("GetBindRole"))
        self.assertNotIn("web_auth_expired", result)
        self.assertEqual([a["status"] for a in result["activities"]], ["有待处理项", "执行完成"])

    def test_legacy_sign_already_claimed_still_queries(self):
        save_daoju_authorization(self.directory, self.local)
        states = iter(("0", "1"))
        def respond(method, url, **options):
            if (options.get("data") or {}).get("iFlowId") == "153729":
                return self.response(json.dumps({"flowRet": {"iRet": 0, "sOutValue1": next(states), "sOutValue2": 0}}))
            if (options.get("data") or {}).get("iFlowId") == "96939":
                return self.response('{"flowRet":{"iRet":10001,"sMsg":"今日已签到"}}')
            return self.respond(method, url, **options)
        self.send.side_effect = respond
        result = run_activities(self.directory, only="daoju")
        self.assertEqual([c.kwargs["data"]["iFlowId"] for c in self.send.call_args_list if c.kwargs.get("data")],
                         ["153729", "96939", "153729", "324410", "321961"])
        self.assertFalse(result["pending"])
        self.assertEqual(result["daoju_balance"], 5)

    def test_unrecognized_response_and_account_mismatch(self):
        self.send.return_value = self.response('{}')
        result = run_activities(self.directory, only="xinyue")
        self.assertIn("未返回明确结果", str(result["pending"]))
        save_config(self.directory, {**self.config, "web_cookie": self.web.replace("123456", "888888")})
        self.assertTrue(run_activities(self.directory, only="xinyue")["pending"])
        self.assertEqual(self.send.call_count, 1)

    def test_guide_records_once_and_rechecks(self):
        for status, expected in [(0, ["553424"]), (1, [])]:
            with patch.object(IdeActivity, "check_role", return_value=True), patch("activity_ide.visit_guide") as visit, \
                    patch("activity_http.ActivityHttp.json", return_value={}), patch.object(IdeActivity, "call") as call:
                call.side_effect = [{"sLook": "1", "sHoldGift": 1}, {}, {"sLook": status, "sHoldGift": 1}, {}]
                save_config(self.directory, {**self.config, "enabled": ["guide26"]})
                result = run_activities(self.directory, only="guide26")
                visit.assert_called_once()
                self.assertEqual([c.args[0] for c in call.call_args_list], ["553420", "553425", "553420"] + expected)
                self.assertEqual(bool(result["pending"]), status == 1)

    def test_business_error_keeps_other_rewards_and_redacts_response(self):
        self.send.side_effect = [self.response('{"ret":0,"data":{"iRet":2003,"sMsg":"条件未达成 offline"}}')] + [
            self.response('{"ret":0}') for _ in range(3)]
        result = run_activities(self.directory, only="gbot26")
        self.assertEqual(self.send.call_count, 4)
        self.assertNotIn("offline", str(result))
        self.assertIn("2003", str(result["pending"]))

    def test_rate_limit_stops_remaining_requests(self):
        self.send.return_value = self.response('{"ret":429,"msg":"稍后重试"}')
        result = run_activities(self.directory, only="xinyue")
        self.assertEqual(self.send.call_count, 1)
        self.assertIn("429", str(result["pending"]))
