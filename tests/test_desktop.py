"""离线验证，只用临时账户和模拟响应。"""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from activity_catalog import available_activities, ACTIVITIES, WEB_ACTIVITIES
from activity_config import load_config, save_config, save_account_authorization, validate_config
from activity_http import ActivityError, WebAuthError
from activity_ide import ARENA_TASKS, WEGAME_REWARDS, IDE_ACTIVITIES, IdeActivity
from activity_login import check_website, existing_account, website_status
from desktop_login import LoginFlow
from activity_runner import run_activities
from activity_tasks import PLANNED_TASKS
from desktop_storage import read_json, write_json
from desktop_worker import save_summary


class DesktopTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "accounts" / ("a" * 32)
        self.account = {"uin": "123456", "userId": "123", "token": "offline"}
        self.cookie = "uin=o123456; skey=offline"
        write_json(self.directory / "session.json", self.account)
        self.prevent_network = patch("requests.Session.request", side_effect=AssertionError("禁止联网"))
        self.prevent_network.start()
        self.addCleanup(self.prevent_network.stop)

    def result(self):
        return read_json(self.directory / "result.json")

    def status(self):
        return website_status(load_config(self.directory), self.result())

    def test_dates_and_config(self):
        self.assertEqual(WEB_ACTIVITIES, IDE_ACTIVITIES.keys())
        self.assertEqual(ACTIVITIES.keys(), PLANNED_TASKS.keys())
        write_json(self.directory / "activity_settings.json",
                   {"enabled": ["recall", "landing"], "lottery": True, "web_cookie": self.cookie})
        upgraded = load_config(self.directory)
        self.assertEqual(set(upgraded["enabled"]), set(available_activities()))
        self.assertFalse(upgraded["lottery"])
        for enabled in [["invalid"], ["guide26", "guide26"], [{}]]:
            with self.assertRaises(ValueError):
                validate_config({"enabled": enabled})
        self.assertNotIn("wegame26", available_activities(datetime(2026, 12, 1, 9, 59)))
        self.assertIn("wegame26", available_activities(datetime(2026, 12, 23, 15, 59, 59, tzinfo=timezone.utc)))
        self.assertNotIn("wegame26", available_activities(datetime(2026, 12, 23, 16, tzinfo=timezone.utc)))
        self.assertIn("festival26", available_activities(datetime(2027, 1, 6, 18)))
        self.assertNotIn("festival26", available_activities(datetime(2027, 1, 6, 18, 0, 1)))

    def test_repeat_login_keeps_account_settings(self):
        target = self.directory.parent / ("b" * 32)
        write_json(target / "session.json", self.account)
        write_json(target.parent.parent / "accounts.json", [{"id": target.name}])
        self.assertEqual(existing_account(self.directory, "654321"), self.directory)
        self.assertEqual(existing_account(self.directory, "o00123456"), target)
        save_config(target, {"enabled": ["phone"], "lottery": True, "web_cookie": self.cookie})
        with patch.object(IdeActivity, "__init__", return_value=None), patch.object(
                IdeActivity, "query_binding", return_value=("43", "456")), patch(
                "desktop_login.website_login") as website:
            self.assertEqual(self.login(), 0)
            website.assert_not_called()
        config = load_config(target)
        self.assertEqual(config["enabled"], ["phone"])
        self.assertTrue(config["lottery"])
        self.assertEqual(website_status(config, read_json(target / "result.json")), "已验证")
        self.assertFalse(load_config(self.directory)["web_cookie"])

    def test_mismatch_no_write(self):
        with self.assertRaises(ActivityError):
            check_website(self.directory, "uin=o777777; skey=wrong")
        with self.assertRaises(ActivityError):
            save_account_authorization(self.directory, "uin=o111111; skey=wrong")
        self.assertFalse(load_config(self.directory)["web_cookie"])
        self.assertFalse((self.directory / "result.json").exists())

    def test_verification_never_reuses_stale_success(self):
        save_account_authorization(self.directory, self.cookie)
        with patch("activity_login.verify_website", side_effect=[None, requests.Timeout(), WebAuthError("失效")]):
            for expected in ("已验证", "待验证", "已失效"):
                self.assertEqual(check_website(self.directory), expected)
                self.assertEqual(self.status(), expected)
        self.assertEqual(load_config(self.directory)["web_cookie"], self.cookie)

    def test_empty_grant(self):
        self.assertEqual(check_website(self.directory), "未授权")
        self.assertEqual(self.status(), "未授权")

    def login(self, website_only=False, retries=0, assistant_error=None):
        flow = LoginFlow(self.directory, website_only)
        self.steps = []
        def render(web, title, message, image, retry):
            nonlocal retries
            self.steps.append((title, message))
            if retry:
                if retries:
                    retries -= 1
                    flow.retry.set()
                else:
                    flow.closed.set()
        with patch("desktop_login.assistant_login", side_effect=assistant_error) as assistant:
            flow.run(render)
            self.assertEqual(assistant.call_count, 0 if website_only else 1)
        return flow.result

    def test_first_login_continues_to_website(self):
        def collect(events, stopped):
            events.put(("qr", b"offline"))
            events.put(("status", "已扫码"))
            events.put(("success", self.cookie))
        with patch("activity_web_login.collect_web_cookie", collect), patch(
                "activity_login.verify_website") as verify, patch("activity_runner.run_activities") as run:
            self.assertEqual(self.login(), 0)
            verify.assert_called_once_with(self.account, self.cookie)
            run.assert_not_called()
        self.assertIn("扫码授权官网", [title for title, _ in self.steps])
        self.assertNotIn(self.cookie, str(self.steps))
        self.assertEqual(self.status(), "已验证")

    def test_retry_wrong_qq_does_not_restart_assistant(self):
        grants = iter(["uin=o654321; skey=wrong", self.cookie])
        def collect(events, stopped):
            events.put(("success", next(grants)))
        with patch("activity_web_login.collect_web_cookie", collect), patch(
                "activity_login.verify_website") as verify:
            self.assertEqual(self.login(retries=1), 0)
            verify.assert_called_once_with(self.account, self.cookie)
        self.assertIn("不一致", str(self.steps))
        self.assertEqual(self.status(), "已验证")

    def test_skip_preserves_assistant(self):
        def skip(directory, show, closed):
            closed.set()
        with patch("desktop_login.website_login", side_effect=skip):
            self.assertEqual(self.login(), 0)
            self.assertEqual(self.login(website_only=True), 4)
        self.assertEqual(read_json(self.directory / "session.json"), self.account)
        self.assertEqual(self.status(), "未授权")

    def test_assistant_cancel_never_opens_website(self):
        with patch("desktop_login.website_login") as website:
            self.assertEqual(self.login(assistant_error=ActivityError("已取消")), 4)
            website.assert_not_called()

    def test_website_only_keeps_expired_assistant_and_history(self):
        write_json(self.directory / "result.json", {"auth_expired": True, "history": [1]})
        save_account_authorization(self.directory, self.cookie)
        with patch("activity_login.verify_website", side_effect=[requests.Timeout(), None]), patch(
                "desktop_login.website_login") as website:
            self.assertEqual(self.login(website_only=True, retries=1), 0)
            website.assert_not_called()
        self.assertTrue(self.result()["auth_expired"])
        self.assertEqual(self.result()["history"], [1])
        self.assertEqual(self.status(), "已验证")

    def test_expired_website_requests_new_scan(self):
        save_account_authorization(self.directory, self.cookie)
        with patch("activity_login.verify_website", side_effect=WebAuthError("expired")), patch(
                "desktop_login.website_login", side_effect=ActivityError("已取消")) as website:
            self.assertEqual(self.login(website_only=True), 4)
            website.assert_called_once()
        self.assertEqual(self.status(), "已失效")

    def test_skip_during_verification_does_not_store_new_authorization(self):
        closed = Event()
        with patch("activity_login.verify_website", side_effect=lambda *_: closed.set()):
            check_website(self.directory, self.cookie, cancelled=closed)
        self.assertFalse(load_config(self.directory)["web_cookie"])

    def test_website_only_without_account_never_starts_a_scan(self):
        (self.directory / "session.json").unlink()
        with patch("desktop_login.website_login") as website:
            self.assertEqual(self.login(website_only=True), 2)
            website.assert_not_called()

    def test_unverified_candidate_is_not_saved(self):
        with patch("activity_login.verify_website", side_effect=requests.Timeout()):
            self.assertEqual(check_website(self.directory, self.cookie), "待验证")
        self.assertFalse(load_config(self.directory)["web_cookie"])

    def activity(self, key, lottery=False):
        http = Mock()
        http.json.return_value = {"sIdeUrl": "x6m5.ams.game.qq.com/ide/"}
        activity = IdeActivity(http, key, ACTIVITIES[key][2], self.account,
                               {"web_cookie": self.cookie, "lottery": lottery})
        activity.check_role = Mock(return_value={})
        activity.summary = {"actions": [], "pending": []}
        return activity

    def test_check_does_not_claim(self):
        for key in WEB_ACTIVITIES:
            activity = self.activity(key)
            activity.call = Mock()
            activity.run(activity.summary, True)
            activity.call.assert_not_called()

    def test_reject_untrusted_gateway_and_nested_failure(self):
        http = Mock()
        http.json.return_value = {"sIdeUrl": "invalid.test/ide/"}
        with self.assertRaises(ActivityError):
            IdeActivity(http, "phone", "", self.account, {"web_cookie": self.cookie})
        activity = self.activity("phone")
        activity.description["flows"] = {"1": {"sIdeToken": "offline"}}
        activity.http.json.return_value = {"details": {"jData": {"iRet": 101}}}
        with self.assertRaises(WebAuthError):
            activity.call("1")

    def test_wegame_claims_only_remaining(self):
        for lottery in (False, True):
            activity = self.activity("wegame26", lottery)
            holds = {key: {"iUsedNum": 1} for _, _, key in WEGAME_REWARDS}
            holds["hold_daily_loginCoin"] = {"iUsedNum": 0}
            holds["hold_daily_lottery"] = {"iLeftNum": 1}
            activity.call = Mock(return_value={"jHolds": holds})
            activity.run(activity.summary, False)
            calls = [c.args[0] for c in activity.call.call_args_list]
            self.assertEqual(calls, ["643228", "643440"] + (["643245"] if lottery else []))

    def test_festival(self):
        activity = self.activity("festival26", True)
        state = {"sGreetingStatus": "claimed", "sDailyAbyssStatus": "claimable",
                 "iLotteryChance": 1, "recoveryList": [{"sTaskKey": "recovery1", "sStatus": "to_complete"}],
                 "cumulativeList": [{"sStatus": "claimed"}, {"sStatus": "claimable"}]}
        activity.call = Mock(return_value={"result": state})
        activity.run(activity.summary, False)
        self.assertEqual([c.args[0] for c in activity.call.call_args_list],
                         ["646565", "646567", "646565", "646568", "646565", "646571"])
        activity.call.assert_called_with("646571", sLevelKey="6")

    def test_arena_weeks_and_levels(self):
        holds = {key: {"iUsedNum": 1} for _, _, key in ARENA_TASKS}
        for key in ("week_wtask_dedup", "week_wtask3", "week_wtask4"):
            holds[key] = {"iLeftNum": 0}
        holds.update({f"total_lv_{n}": {"iUsedNum": n != 11} for n in range(1, 22)})
        holds.update(total_all_reward_4={"iUsedNum": 0}, total_rank_reward={"iUsedNum": 0})
        for day in (18, 21, 25):
            activity = self.activity("arena26")
            activity.call = Mock(return_value={"jHolds": holds, "totalUexp": 21000, "teamList": [{}, {}]})
            with patch("activity_ide.beijing_now", return_value=datetime(2026, 12, day)):
                activity.run(activity.summary, False)
            calls = [c.args[0] for c in activity.call.call_args_list]
            self.assertEqual("641383" in calls, day == 18)
            if day == 18:
                activity.call.assert_any_call("641383", rewardId="4")
            self.assertEqual("641385" in calls, day == 25)
            activity.call.assert_called_with("645858", rewardId="11")
            self.assertNotIn("645861", calls)

    def test_single_and_history(self):
        save_config(self.directory, {"enabled": ["guide26", "phone"], "web_cookie": self.cookie})
        write_json(self.directory / "result.json", {"level": 18, "activity_tasks": {"phone": []}})
        with patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 18)), patch.object(
                IdeActivity, "__init__", return_value=None), patch.object(IdeActivity, "run") as run:
            summary = run_activities(self.directory, only="guide26")
            run.assert_called_once()
            with self.assertRaises(ActivityError):
                run_activities(self.directory, only="wegame26")
        for _ in range(32):
            save_summary(self.directory, summary, "run:guide26")
        self.assertEqual(self.result()["level"], 18)
        self.assertIn("phone", self.result()["activity_tasks"])
        self.assertEqual(len(self.result()["history"]), 30)
        save_summary(self.directory, summary, "details")
        self.assertEqual(len(self.result()["history"]), 30)
        self.assertNotIn("offline", str(self.result()["history"]))

    def new_activity(self):
        http = Mock()
        http.json.return_value = {
            "sIdeUrl": "x6m5.ams.game.qq.com/ide/",
            "default_tpls": [{"tpl": "bind_area", "query_map_id": "1", "bind_map_id": "2"}],
            "flows": {"1": {"sIdeToken": "offline"}, "2": {"sIdeToken": "offline"}}}
        session = {**self.account, "sPartition": "43", "sRoleId": "111", "serverName": "测试区",
                   "uniqueRoleId": "222", "areaId": "35"}
        activity = IdeActivity(http, "phone", "", session, {"web_cookie": self.cookie})
        http.request.return_value = Mock(is_redirect=False, text=(
            "var info={retCode:0,data:'result=0&msg=2|321 Other|111 Hero|',"
            "checkparam:'offline',md5str:'example'};"))
        return activity

    def test_existing_role_remains(self):
        activity = self.new_activity()
        activity.http.json.return_value = {"jData": {"bindarea": {"Farea": 88, "FroleId": 321}}}
        self.assertEqual(activity.check_role(False), ("88", "321"))
        activity.http.request.assert_not_called()
        self.assertEqual(activity.http.json.call_count, 2)

    def test_auto_bind_uses_server_and_original_id_then_verifies(self):
        activity = self.new_activity()
        activity.http.json.side_effect = [
            {"jData": {"bindarea": None}}, {"jData": {"iRet": 0}},
            {"jData": {"bindarea": {"Farea": "43", "FroleId": "111"}}}]
        self.assertEqual(activity.check_role(False), ("43", "111"))
        self.assertEqual(activity.http.request.call_args.kwargs["params"]["area"], "43")
        commit = activity.http.json.call_args_list[-2].kwargs["data"]
        self.assertEqual((commit["sPartition"], commit["sRoleId"], commit["sRoleName"]), ("43", "111", "Hero"))
        self.assertEqual(activity.http.json.call_count, 4)

    def test_unbound_check_never_writes(self):
        activity = self.new_activity()
        activity.http.json.return_value = {"jData": {"bindarea": {}}}
        activity.run({"pending": [], "actions": []}, True)
        activity.http.request.assert_not_called()
        self.assertEqual(activity.http.json.call_count, 2)

    def test_mismatch_after_binding_stops_before_reward(self):
        activity = self.new_activity()
        activity.http.json.side_effect = [
            {"jData": {"bindarea": None}}, {"jData": {"iRet": 0}},
            {"jData": {"bindarea": {"Farea": "43", "FroleId": "321"}}}]
        summary = {"pending": [], "actions": []}
        activity.run(summary, False)
        self.assertEqual(len(summary["pending"]), 1)
        self.assertEqual(activity.http.json.call_count, 4)

    def test_missing_or_inconsistent_roles_never_bind(self):
        for role in ({"Farea": 123}, {"Farea": 1, "FroleId": 55, "Fuin": "654321"}, None):
            activity = self.new_activity()
            activity.session["sRoleId"] = "999"
            activity.http.json.return_value = {"jData": {"bindarea": role}}
            with self.assertRaises(ActivityError):
                activity.check_role(False)
            self.assertEqual(activity.http.json.call_count, 2)

    def test_first_authorization_enables_current_activities(self):
        with patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 18)):
            self.assertEqual(load_config(self.directory)["enabled"], ["chronicle"])
            save_account_authorization(self.directory, self.cookie)
            self.assertEqual(set(load_config(self.directory)["enabled"]), set(ACTIVITIES))

    def test_full_web_run_skips_broken_activity_then_claims(self):
        save_config(self.directory, {"web_cookie": self.cookie, "enabled": ["phone", "guide26"]})
        calls = []
        def reply(method, url, **kwargs):
            if method == "GET":
                key = "phone" if url.endswith(IDE_ACTIVITIES["phone"]) else "guide26"
                binding = "414379" if key == "phone" else "553421"
                return {"default_tpls": [{"tpl": "bind_area", "query_map_id": binding}],
                        "flows": {flow: {"sIdeToken": "offline"} for flow in (binding, "553420", "553424")}}
            flow = kwargs["data"]["iChartId"]
            calls.append(flow)
            if flow == "414379":
                raise ActivityError("该项不可用")
            if flow == "553421":
                return {"jData": {"bindarea": {"Farea": 43, "FroleId": 111}}}
            if flow == "553420":
                return {"jData": {"sHoldGift": 1}}
            return {"jData": {"iRet": 0}}
        with patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 18)), patch(
                "activity_http.ActivityHttp.json", side_effect=reply):
            result = run_activities(self.directory)
        self.assertEqual(calls, ["414379", "553421", "553420", "553424"])
        self.assertEqual([a["status"] for a in result["activities"]], ["有待处理项", "执行完成"])

    def test_empty_selection_is_not_a_successful_claim(self):
        save_config(self.directory, {"enabled": []})
        with self.assertRaises(ActivityError):
            run_activities(self.directory)
        self.assertEqual(run_activities(self.directory, check_only=True)["activities"], [])
