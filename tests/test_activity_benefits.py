"""活动覆盖、独立授权和前置任务的离线回归。"""
from datetime import datetime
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
        self.assertEqual(len(ACTIVITIES), 9)
        self.assertEqual(len(PORTALS), 5)
        self.assertEqual(len({row[2] for row in (*ACTIVITIES.values(), *PORTALS.values())}), 14)
        self.assertEqual(set(default_config(self.web)["enabled"]), set(ACTIVITIES) - {"daoju"})
        self.assertEqual(set(available_portals(datetime(2026, 12, 26))), {"columns", "start", "kazan"})
        self.assertNotIn("gbot26", available_activities(datetime(2026, 12, 30)))
        for key in PORTALS:
            with self.assertRaises(ValueError):
                validate_config({"enabled": [key]})
            with self.assertRaises(ActivityError):
                run_activities(self.directory, only=key)
        self.send.assert_not_called()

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
        self.assertEqual(run_activities(self.directory, check_only=True)["pending"], [])
        self.send.assert_not_called()

    def test_run_three_activities_and_tasks(self):
        save_daoju_authorization(self.directory, self.local)
        result = run_activities(self.directory)
        self.assertFalse(result["pending"])
        calls = [c.kwargs for c in self.send.call_args_list]
        self.assertEqual([c["json"]["flow_id"] for c in calls[:9]],
                         ["506461", "506464", "506645", "506646", "130233", "131049", "131050", "131051", "131111"])
        self.assertEqual([c["data"]["iFlowId"] for c in calls[9:]], ["96939", "153729"])
        self.assertEqual([c["json"]["act_id"] for c in calls[:9]], ["30404"] * 4 + ["15488"] * 5)
        for c in calls[:9]:
            self.assertNotIn("Cookie", c["headers"])
            self.assertEqual(c["headers"]["T-APPID"], "1105742785")
        for c in calls[9:]:
            self.assertNotIn("T-ACCESS-TOKEN", c["headers"])
        self.assertNotIn("offline", str(result))
        self.assertNotIn("legacy", str(result))
        self.assertEqual(len(activity_task_rows(self.config, {})), 14)
        self.assertEqual(len(result["activities"]), 3)

    def test_daoju_requires_separate_grant_without_blocking_other_activities(self):
        result = run_activities(self.directory)
        self.assertEqual(self.send.call_count, 9)
        self.assertEqual(len(result["pending"]), 1)
        self.assertIn("道聚城授权", result["pending"][0])
        self.assertNotIn("web_auth_expired", result)

    def test_ceiba_nested_error_stops_only_current_activity(self):
        self.send.side_effect = [self.response('{"ret":0,"data":"{\\"iRet\\":401}"}')] + [
            self.response('{"ret":0}') for _ in range(5)]
        save_config(self.directory, {**self.config, "enabled": ["gbot26", "xinyue"]})
        result = run_activities(self.directory)
        self.assertEqual(self.send.call_count, 6)
        self.assertNotIn("web_auth_expired", result)
        self.assertEqual([a["status"] for a in result["activities"]], ["有待处理项", "执行完成"])

    def test_legacy_sign_already_claimed_still_queries(self):
        save_daoju_authorization(self.directory, self.local)
        self.send.side_effect = [self.response('{"flowRet":{"iRet":10001,"sMsg":"今日已签到"}}'),
                                 self.response('{"modRet":{"iRet":0}}')]
        result = run_activities(self.directory, only="daoju")
        self.assertFalse(result["pending"])
        self.assertEqual(self.send.call_count, 2)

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

    def test_wegame_needs_today_copy_and_server_confirmation(self):
        for day, flag, size, flows in (
            ("2026-12-17", 1, 3, ["644085"]),
            ("2026-12-18", 1, 0, ["643242", "643228", "644085"]),
            ("2026-12-18", 0, 3, ["643242", "643228", "644085"]),
            ("2026-12-18", 1, 3, ["643242", "643228", "644085", "643445"]),
        ):
            activity = object.__new__(IdeActivity)
            activity.config = {"wegame_copy_date": day}
            activity.summary = {"actions": [], "pending": []}
            refreshed = {"hold_daily_shareFlag": {"iUsedNum": flag}, "hold_daily_shareCopy": {"iUsedNum": 0}}
            activity.call = Mock(side_effect=lambda flow: {"644085": {"teamList": [{}] * size},
                                                           "643228": {"jHolds": refreshed}}.get(flow, {}))
            with patch("activity_ide.beijing_now", return_value=datetime(2026, 12, 18)):
                activity.wegame_coins({"hold_daily_shareFlag": {"iUsedNum": 0}},
                                      [("分享奖励", "643445", "hold_daily_shareCopy")])
            self.assertEqual([c.args[0] for c in activity.call.call_args_list], flows)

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
