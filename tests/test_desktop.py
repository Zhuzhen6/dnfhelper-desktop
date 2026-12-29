"""离线验证，只用临时账户和模拟响应。"""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from activity_binding import default_role
from activity_catalog import available_activities, ACTIVITIES, WEB_ACTIVITIES
from activity_config import load_config, save_config, save_account_authorization, validate_config
from activity_http import ActivityError, WebAuthError, has_web_grant, web_cookie_header
from activity_ide import IDE_ACTIVITIES, IdeActivity, visit_guide
from activity_login import check_website, existing_account, verify_website, website_status
from desktop_login import LoginFlow, sync_website
from dual_login import PT4_ENDPOINTS, TARGETS, pt4_hydrate, website_cookie_from_session
from qq_connect import (QQ_CONNECT_APPID, authorize_code, code_to_openid, compute_gtk,
                        graph_pskey, qq_connect_cookie, trusted_graph_url)
from qq_login import hash33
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
        self.assertEqual(WEB_ACTIVITIES, IDE_ACTIVITIES.keys() | {"xinyue", "gbot26", "daoju"})
        self.assertEqual(ACTIVITIES.keys(), PLANNED_TASKS.keys())
        write_json(self.directory / "activity_settings.json",
                   {"enabled": ["recall", "landing"], "lottery": True, "web_cookie": self.cookie})
        upgraded = load_config(self.directory)
        self.assertEqual(set(upgraded["enabled"]), set(available_activities()))
        self.assertTrue(upgraded["lottery"])
        for enabled in [["invalid"], ["guide26", "guide26"], [{}]]:
            with self.assertRaises(ValueError):
                validate_config({"enabled": enabled})
        self.assertIn("festival26", available_activities(datetime(2027, 1, 6, 10, tzinfo=timezone.utc)))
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

    def test_jianbao_login_shows_target_suffix_and_skips_other_grants(self):
        from unittest.mock import ANY
        from desktop_login import _account_suffix
        self.assertEqual(_account_suffix(self.directory), " · 尾号 3456")
        self.assertEqual(_account_suffix(self.directory / "missing"), "")
        for dual in (True, False):
            flow = LoginFlow(self.directory, assistant_only=True)
            with patch("desktop_login.assistant_login", return_value=dual) as login, \
                 patch("desktop_login.check_website") as verify, patch("desktop_login.sync_website") as sync:
                flow.run(Mock())
                login.assert_called_once_with(self.directory, ANY, flow.closed, assistant_only=True)
                self.assertEqual(flow.result, 0)
                verify.assert_not_called()
                sync.assert_not_called()
        self.assertFalse((self.directory / "result.json").exists())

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

    def test_single_scan_syncs_website_without_second_qr(self):
        write_json(self.directory / "qq_oauth.json", {"_url": "https://ssl.ptlogin2.qq.com/jump"})
        seen = []
        def sync(target, success_url, show, closed):
            seen.append((target, success_url))
            self.assertEqual(check_website(target, self.cookie), "已验证")
            return True
        with patch("desktop_login.sync_website", side_effect=sync) as synced, patch(
                "activity_login.verify_website") as verify, patch("desktop_login.website_login") as website:
            self.assertEqual(self.login(), 0)
        synced.assert_called_once()
        self.assertEqual(seen, [(self.directory, "https://ssl.ptlogin2.qq.com/jump")])
        verify.assert_called_once_with(self.account, self.cookie)
        website.assert_not_called()
        self.assertNotIn("扫码授权官网", [title for title, _ in self.steps])
        self.assertEqual(self.status(), "已验证")

    def test_single_scan_never_saves_other_qq_or_unverified_cookie(self):
        for cookie, failure in (("uin=o654321; skey=wrong", None), (self.cookie, requests.Timeout())):
            with patch("dual_login.website_cookie_from_session", return_value=cookie), patch(
                    "activity_login.verify_website", side_effect=failure):
                self.assertFalse(sync_website(self.directory, "", lambda *_: None, Event()))
            self.assertFalse(load_config(self.directory)["web_cookie"])
            self.assertFalse((self.directory / "result.json").exists())

    def test_failed_single_scan_falls_back_to_website_qr(self):
        def collect(events, stopped):
            events.put(("qr", b"offline"))
            events.put(("success", self.cookie))
        with patch("dual_login.website_cookie_from_session", return_value=""), patch(
                "activity_web_login.collect_web_cookie", collect), patch("activity_login.verify_website") as verify:
            self.assertEqual(self.login(), 0)
        verify.assert_called_once_with(self.account, self.cookie)
        titles = [title for title, _ in self.steps]
        self.assertIn("正在同步官网授权", titles)
        self.assertIn("扫码授权官网", titles)
        self.assertEqual(self.status(), "已验证")

    def ticket_session(self):
        session = requests.Session()
        for name, value in (("supertoken", "ticket"), ("superkey", "super")):
            session.cookies.set(name, value, domain="ptlogin2.qq.com", path="/")
        return session

    def grant(self, session, response=None):
        for name, value in (("uin", "o0123456"), ("skey", "web")):
            session.cookies.set(name, value, domain=".qq.com", path="/")
        return response or Mock(is_redirect=False)

    def test_pt4_uses_scan_ticket_and_follows_login_hosts_only(self):
        session, calls = self.ticket_session(), []
        def reply(method, url, **options):
            calls.append((url, options))
            if "pt4_auth" in url:
                return Mock(text="ptui_auth_CB('0','http://ptlogin2.qq.com/check_si_v1?x=1');")
            return self.grant(session)
        with patch("requests.Session.request", side_effect=reply):
            self.assertEqual(pt4_hydrate(session, *TARGETS[0]), "uin=o0123456; skey=web")
        daid, appid, s_url = TARGETS[0]
        self.assertEqual(calls[0][1]["params"], {"daid": daid, "appid": appid, "s_url": s_url,
                                                 "auth_token": str(hash33("ticket"))})
        self.assertEqual(calls[0][1]["headers"]["Referer"], "https://xui.ptlogin2.qq.com/")
        self.assertTrue(calls[0][0].startswith(PT4_ENDPOINTS[0]))
        self.assertTrue(calls[1][0].startswith("https://ptlogin2.qq.com/check_si_v1"))

    def test_pt4_never_requests_untrusted_jump(self):
        for jump in ("https://evil.example/steal", "http://localhost.ptlogin2.qq.com/x", "https://u:p@ptlogin2.qq.com/"):
            session, calls = self.ticket_session(), []
            def reply(method, url, **options):
                calls.append(url)
                return Mock(text=f"ptui_auth_CB('0','{jump}');")
            with patch("requests.Session.request", side_effect=reply):
                self.assertEqual(pt4_hydrate(session, *TARGETS[0]), "")
            self.assertEqual(len(calls), 1)

    def test_rejected_pt4_tries_every_target(self):
        session, calls = self.ticket_session(), []
        def reply(method, url, **options):
            calls.append(url)
            return Mock(text="ptui_auth_CB('4','x');")
        with patch("requests.Session.request", side_effect=reply):
            self.assertEqual(website_cookie_from_session(session), "")
        self.assertEqual(len(calls), len(TARGETS) * len(PT4_ENDPOINTS))

    def test_no_ticket_or_cancelled_scan_never_requests(self):
        for session, cancelled in ((requests.Session(), None), (self.ticket_session(), Event())):
            if cancelled:
                cancelled.set()
            with patch("requests.Session.request") as request:
                self.assertEqual(website_cookie_from_session(session, "https://ssl.ptlogin2.qq.com/x" if cancelled else "", cancelled), "")
            request.assert_not_called()

    def test_scan_login_jump_is_followed_before_pt4(self):
        session, calls = self.ticket_session(), []
        def reply(method, url, **options):
            calls.append(url)
            return self.grant(session)
        with patch("requests.Session.request", side_effect=reply):
            self.assertEqual(website_cookie_from_session(session, "https://ssl.ptlogin2.qq.com/jump"), "uin=o0123456; skey=web")
        self.assertEqual(len(calls), 1)
        with patch("requests.Session.request") as request:
            self.assertEqual(website_cookie_from_session(session), "uin=o0123456; skey=web")
        request.assert_not_called()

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

    @patch("activity_ide.visit_guide")
    def test_check_does_not_claim(self, visit):
        for key in IDE_ACTIVITIES:
            activity = self.activity(key)
            activity.call = Mock()
            activity.run(activity.summary, True)
            activity.call.assert_not_called()
        visit.assert_not_called()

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

    def test_phone_limit_does_not_block_first_gift_or_spend_points(self):
        for balance, expected in (("6", ["414203", "415395"]), (4, ["414203", "415395", "415262"])):
            activity = self.activity("phone")
            activity.call = Mock(return_value={"iIntegral": balance, "bindFlag": "0",
                                               "isMonthDo": "0", "isGetReward": 0})
            activity.run(activity.summary, False)
            self.assertEqual([c.args[0] for c in activity.call.call_args_list], expected)
            if balance == "6":
                self.assertIn("6", str(activity.summary["pending"]))

    def test_worker_reports_prerequisite_once_and_preserves_history(self):
        import os
        from desktop_worker import run_worker

        save_config(self.directory, {"enabled": ["phone"], "web_cookie": self.cookie})
        full = {"iIntegral": "6", "bindFlag": "0", "isMonthDo": "0", "isGetReward": 1}
        with patch.dict(os.environ), patch("activity_http.ActivityHttp.json", return_value={}), \
                patch.object(IdeActivity, "check_role", return_value=True), \
                patch.object(IdeActivity, "call", return_value=full):
            self.assertEqual(run_worker(self.directory, "run:phone"), 1)
        log = (self.directory / "current.log").read_text(encoding="utf-8")
        self.assertEqual(log.count("积分已满"), 1)
        self.assertIn("共 1 项待处理", log)
        self.assertEqual(self.result()["history"][0]["pending"], 1)

    def test_manual_like_collection_routes_to_one_activity_and_allows_renewal(self):
        import os
        from desktop_worker import run_worker

        panel = Mock()
        summary = {"activities": [{"id": "jianbao26"}], "web_auth_fingerprint": "", "pending": []}
        with patch.dict(os.environ), patch("activity_runner.run_activities", return_value=summary) as run, \
                patch("desktop_worker._renew_for_jianbao", return_value=self.account) as renew:
            action = "run:jianbao26:collect"
            self.assertEqual(run_worker(self.directory, action, show_share=panel), 0)
            options = run.call_args.kwargs
            self.assertEqual(options["only"], "jianbao26")
            self.assertTrue(options["collect_only"])
            self.assertFalse(options["check_only"] or options["recovery"])
            self.assertIsNone(options["show_share"])
            self.assertEqual(options["renew"](), self.account)
            renew.assert_called_once_with(self.directory.resolve())
            self.assertEqual(self.result()["history"][0]["action"], action)
            self.assertEqual(run_worker(self.directory, "run:phone:collect"), 2)
            run.assert_called_once()
            self.assertEqual(run_worker(self.directory, "run:jianbao26", show_share=panel), 0)
            self.assertNotIn("collect_only", run.call_args.kwargs)
            self.assertIs(run.call_args.kwargs["show_share"], panel)

    def test_guide_rejects_redirect_or_unexpected_page(self):
        for code, content in ((302, b"/cp/a20260107guide/"), (200, b"login")):
            with patch("activity_ide.requests.get", return_value=Mock(status_code=code, content=content)) as get:
                with self.assertRaises(ActivityError):
                    visit_guide()
                get.assert_called_once_with(ACTIVITIES["guide26"][2], timeout=15, allow_redirects=False)

    def test_festival_visit_rechecks_before_claim_and_preserves_lottery_switch(self):
        for confirmed in ("claimable", "to_complete", "claimed"):
            activity = self.activity("festival26")
            state = {"sGreetingStatus": "claimed", "sDailyAbyssStatus": "claimed",
                     "cumulativeList": [], "iLotteryChance": 10}
            def response(flow, **kw):
                if flow == "646565":
                    status = "to_complete" if activity.call.call_count == 1 else confirmed
                    return {"result": {**state, "recoveryList": [{"sTaskKey": "recovery2", "sStatus": status}]}}
                return {"iRet": 0}
            activity.call = Mock(side_effect=response)
            with patch("activity_ide.visit_guide") as visit:
                activity.run(activity.summary, False)
                visit.assert_called_once()
            self.assertEqual([c.args[0] for c in activity.call.call_args_list],
                             ["646565", "647482", "646565"] + (["646570"] if confirmed == "claimable" else []))
            self.assertEqual(bool(activity.summary["pending"]), confirmed == "to_complete")

    def test_festival_failed_visit_does_not_report_or_block_other_task(self):
        activity = self.activity("festival26")
        state = {"sGreetingStatus": "claimed", "sDailyAbyssStatus": "claimed", "cumulativeList": [],
                 "recoveryList": [{"sTaskKey": "recovery2", "sStatus": "to_complete"},
                                  {"sTaskKey": "recovery1", "sStatus": "claimable"}]}
        activity.call = Mock(side_effect=[{"result": state}, {"iRet": 0}])
        with patch("activity_ide.visit_guide", side_effect=ActivityError("访问失败")):
            activity.run(activity.summary, False)
        self.assertEqual([c.args[0] for c in activity.call.call_args_list], ["646565", "646569"])
        self.assertEqual(len(activity.summary["pending"]), 1)

    def test_festival_recheck_failure_keeps_news_error_separate(self):
        activity = self.activity("festival26")
        state = {"sGreetingStatus": "claimed", "sDailyAbyssStatus": "claimed", "cumulativeList": [],
                 "recoveryList": [{"sTaskKey": "recovery2", "sStatus": "to_complete"},
                                  {"sTaskKey": "recovery1", "sStatus": "claimable"}]}
        activity.call = Mock(side_effect=[{"result": state}, {}, requests.Timeout(),
                                          ActivityError("接口返回 2003：参与条件尚未达成", 2003)])
        with patch("activity_ide.visit_guide"):
            activity.run(activity.summary, False)
        self.assertEqual([c.args[0] for c in activity.call.call_args_list],
                         ["646565", "647482", "646565", "646569"])
        page, news = activity.summary["pending"]
        self.assertIn("网页", page)
        self.assertIn("助手资讯", news)
        self.assertIn("2003", news)
        self.assertIn("同一 QQ", news)

    def test_festival_news_checks_both_unclaimed_states_once_and_preserves_other_rewards(self):
        for status in ("to_complete", "claimable"):
            with self.subTest(status=status):
                activity = self.activity("festival26")
                state = {"sGreetingStatus": "claimed", "sDailyAbyssStatus": "claimed",
                         "recoveryList": [{"sTaskKey": "recovery1", "sStatus": status}],
                         "cumulativeList": [{"sStatus": "claimable"}]}
                activity.call = Mock(side_effect=[{"result": state}, ActivityError("条件未达成", 2003), {}])
                activity.run(activity.summary, False)
                self.assertEqual([c.args[0] for c in activity.call.call_args_list], ["646565", "646569", "646571"])
                activity.call.assert_any_call("646569", sTaskKey="recovery1")
                self.assertEqual(len(activity.summary["pending"]), 1)
                self.assertIn("2003", activity.summary["pending"][0])

    def test_festival_news_ambiguous_result_rechecks_without_resubmitting(self):
        for error, verified in ((requests.Timeout(), True), ({}, False), (ActivityError("响应错误"), False)):
            with self.subTest(error=error):
                activity = self.activity("festival26", True)
                state = {"sGreetingStatus": "claimed", "sDailyAbyssStatus": "claimed", "iLotteryChance": 0,
                         "recoveryList": [{"sTaskKey": "recovery1", "sStatus": "claimable"}],
                         "cumulativeList": [{"sStatus": "claimable"}]}
                updated = {**state, "recoveryList": [{"sTaskKey": "recovery1",
                                                      "sStatus": "claimed" if verified else "claimable"}]}
                activity.call = Mock(side_effect=[{"result": state}, error, {"result": updated}, {}])
                activity.run(activity.summary, False)
                self.assertEqual([c.args[0] for c in activity.call.call_args_list],
                                 ["646565", "646569", "646565", "646571"])
                self.assertEqual(bool(activity.summary["pending"]), not verified)

    def test_festival_news_already_claimed_or_missing_never_submits(self):
        for status in ("claimed", "unknown", None):
            activity = self.activity("festival26")
            state = {"sGreetingStatus": "claimed", "sDailyAbyssStatus": "claimed", "cumulativeList": [],
                     "recoveryList": [{"sTaskKey": "recovery1", "sStatus": status}] if status else []}
            activity.call = Mock(return_value={"result": state})
            activity.run(activity.summary, False)
            activity.call.assert_called_once_with("646565")

    def test_festival_news_timeout_and_failed_recheck_keeps_milestones(self):
        activity = self.activity("festival26")
        state = {"sGreetingStatus": "claimed", "sDailyAbyssStatus": "claimed",
                 "recoveryList": [{"sTaskKey": "recovery1", "sStatus": "to_complete"}],
                 "cumulativeList": [{"sStatus": "claimable"}]}
        activity.call = Mock(side_effect=[{"result": state}, requests.Timeout(), requests.Timeout(), {}])
        activity.run(activity.summary, False)
        self.assertEqual([c.args[0] for c in activity.call.call_args_list],
                         ["646565", "646569", "646565", "646571"])
        self.assertEqual(len(activity.summary["pending"]), 1)
        self.assertIn("未重复提交", activity.summary["pending"][0])

    def test_festival_auth_failure_stops_before_public_visit(self):
        activity = self.activity("festival26", True)
        state = {"sGreetingStatus": "claimable", "sDailyAbyssStatus": "claimable",
                 "recoveryList": [{"sTaskKey": "recovery2", "sStatus": "to_complete"}]}
        activity.call = Mock(side_effect=[{"result": state}, WebAuthError("授权过期")])
        with patch("activity_ide.visit_guide") as visit:
            activity.run(activity.summary, False)
            visit.assert_not_called()
        self.assertEqual(activity.call.call_count, 2)
        self.assertTrue(activity.summary["web_auth_expired"])

    def test_festival(self):
        activity = self.activity("festival26", True)
        state = {"sGreetingStatus": "claimed", "sDailyAbyssStatus": "claimable",
                 "iLotteryChance": 1, "recoveryList": [{"sTaskKey": "recovery1", "sStatus": "to_complete"}],
                 "cumulativeList": [{"sStatus": "claimed"}, {"sStatus": "claimable"}]}
        activity.call = Mock(side_effect=lambda flow, **kw: {"result": state} if flow == "646565" else {"iRet": 0})
        activity.run(activity.summary, False)
        self.assertEqual([c.args[0] for c in activity.call.call_args_list],
                         ["646565", "646567", "646569", "646565", "646568", "646565", "646571"])
        activity.call.assert_called_with("646571", sLevelKey="6")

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

    def test_single_assistant_error_is_not_masked_by_previous_success(self):
        write_json(self.directory / "result.json", {"auth_expired": False, "level": 18})
        summary = {"activities": [{"id": "jianbao26"}], "web_auth_fingerprint": "",
                   "auth_expired": True, "pending": ["助手登录失效"]}
        save_summary(self.directory, summary, "run:jianbao26")
        self.assertTrue(self.result()["auth_expired"])
        self.assertEqual(self.result()["level"], 18)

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

    def test_role_selection_respects_explicit_main_flag(self):
        from login_new_account import select_role
        first = {"isMainRole": "0"}
        main = {"isMainRole": "1"}
        self.assertEqual(select_role([first, main]), (main, True))
        self.assertEqual(select_role([first]), (first, True))
        self.assertEqual(select_role([first, {}]), (first, False))
        self.assertEqual(select_role([main, {"isMainRole": True}]), (main, False))

    def test_ambiguous_assistant_role_or_renamed_character_prevents_first_bind(self):
        for update in ({"roleConfirmed": False}, {"roleName": "Other"}):
            activity = self.new_activity()
            activity.session.update(update)
            activity.http.json.return_value = {"jData": {"bindarea": None}}
            with self.assertRaises(ActivityError):
                activity.check_role(False)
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
            self.assertEqual(set(load_config(self.directory)["enabled"]), set(available_activities()))
            self.assertTrue(load_config(self.directory)["lottery"])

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


class QqConnectTests(TestCase):
    """离线验证 graph→QQ 互联路线与活动引擎的双授权支持。"""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "accounts" / ("c" * 32)
        self.directory.mkdir(parents=True)
        self.account = {"uin": "123456", "userId": "123", "token": "offline"}
        write_json(self.directory / "session.json", self.account)
        self.qc_cookie = (f"uin=o0123456; acctype=qc; openid=OPEN123; "
                          f"access_token=TOKEN456; appid={QQ_CONNECT_APPID}")
        self.prevent_network = patch("requests.Session.request", side_effect=AssertionError("禁止联网"))
        self.prevent_network.start()
        self.addCleanup(self.prevent_network.stop)

    def test_gtk_matches_upstream_reference(self):
        self.assertEqual(compute_gtk("test"), 2090756197)

    def test_trusted_graph_url_rejects_other_hosts_and_upgrades_http(self):
        self.assertEqual(trusted_graph_url("http://graph.qq.com/x"), "https://graph.qq.com/x")
        self.assertEqual(trusted_graph_url("https://xui.ptlogin2.qq.com/y"), "https://xui.ptlogin2.qq.com/y")
        for url in ("https://evil.example/x", "http://graph.qq.com.evil.test/x",
                    "https://u:p@graph.qq.com/x", "https://graph.qq.com:8443/x"):
            with self.assertRaises(ActivityError):
                trusted_graph_url(url)

    def test_graph_pskey_reuses_session_cookie_without_request(self):
        session = requests.Session()
        session.cookies.set("p_skey", "graphkey", domain="graph.qq.com", path="/")
        self.assertEqual(graph_pskey(session), "graphkey")

    def test_graph_pskey_hydrates_via_pt4_then_follows_whitelisted_jump(self):
        session = requests.Session()
        for name, value in (("supertoken", "ticket"), ("superkey", "key")):
            session.cookies.set(name, value, domain="ptlogin2.qq.com", path="/")
        calls = []

        def reply(method, url, **options):
            calls.append((url, options))
            if "pt4_auth" in url:
                return Mock(text="ptui_auth_CB('0','http://graph.qq.com/jump');", is_redirect=False)
            if url.startswith("https://graph.qq.com/jump"):
                session.cookies.set("p_skey", "hydrated", domain="graph.qq.com", path="/")
                return Mock(is_redirect=False)
            raise AssertionError(url)

        with patch("requests.Session.request", side_effect=reply):
            self.assertEqual(graph_pskey(session), "hydrated")
        self.assertEqual(calls[0][1]["params"]["daid"], "383")
        self.assertEqual(calls[0][1]["params"]["appid"], "716027609")
        self.assertEqual(calls[0][1]["params"]["auth_token"], str(hash33("ticket")))
        self.assertEqual(calls[0][1]["params"]["s_url"], "https://graph.qq.com/")
        self.assertIn("https://graph.qq.com/jump", calls[1][0])

    def test_graph_pskey_never_jumps_to_untrusted_host(self):
        session = requests.Session()
        session.cookies.set("supertoken", "ticket", domain="ptlogin2.qq.com", path="/")
        calls = []

        def reply(method, url, **options):
            calls.append(url)
            return Mock(text="ptui_auth_CB('0','https://evil.example/steal');", is_redirect=False)

        with patch("requests.Session.request", side_effect=reply):
            self.assertEqual(graph_pskey(session), "")
        self.assertEqual(len(calls), 2)  # 两个 pt4 入口，均未跟随恶意跳转

    def test_authorize_code_posts_gtk_and_reads_redirect_code(self):
        session = requests.Session()
        calls = []

        def reply(method, url, **options):
            calls.append((method, url, options))
            return Mock(headers={"Location": "https://milo.qq.com/cb?code=CODE7&state=STATE"})

        with patch("requests.Session.request", side_effect=reply):
            self.assertEqual(authorize_code(session, "test"), "CODE7")
        method, url, options = calls[0]
        self.assertEqual((method, url), ("POST", "https://graph.qq.com/oauth2.0/authorize"))
        self.assertEqual(options["data"]["client_id"], QQ_CONNECT_APPID)
        self.assertEqual(options["data"]["g_tk"], "2090756197")
        self.assertEqual(options["data"]["redirect_uri"], "https://milo.qq.com/comm-htdocs/login/qc_redirect.html")
        self.assertFalse(options["allow_redirects"])

    def test_code_to_openid_parses_jsonp_and_checks_iret(self):
        session = requests.Session()
        calls = []

        def reply(method, url, **options):
            calls.append((url, options))
            return Mock(text='cb({"iRet":0,"openid":"OPEN123","access_token":"TOKEN456"});')

        with patch("requests.Session.request", side_effect=reply):
            result = code_to_openid(session, "CODE7")
        self.assertEqual(result, {"openid": "OPEN123", "access_token": "TOKEN456", "appid": QQ_CONNECT_APPID})
        url, options = calls[0]
        self.assertEqual(url, "https://ams.game.qq.com/ams/userLoginSvr")
        self.assertEqual(options["params"]["a"], "qcCodeToOpenId")
        self.assertEqual(options["params"]["qc_code"], "CODE7")
        self.assertEqual(options["params"]["appid"], QQ_CONNECT_APPID)

        # 实测接口用 try{...}catch 包裹，同样能解析。
        wrapped = 'try{cb({"iRet":0,"openid":"OPEN123","access_token":"TOKEN456"});}catch(e){}'
        with patch("requests.Session.request", return_value=Mock(text=wrapped)):
            self.assertEqual(code_to_openid(session, "CODE7")["openid"], "OPEN123")

        with patch("requests.Session.request", return_value=Mock(text='cb({"iRet":1001});')):
            self.assertEqual(code_to_openid(session, "CODE7"), {})

    def test_qq_connect_cookie_full_chain(self):
        session = requests.Session()
        session.cookies.set("p_skey", "graphkey", domain="graph.qq.com", path="/")
        urls = []

        def reply(method, url, **options):
            urls.append(url)
            if url == "https://graph.qq.com/oauth2.0/authorize":
                return Mock(headers={"Location": "https://milo.qq.com/cb?code=CODE7"})
            if url == "https://ams.game.qq.com/ams/userLoginSvr":
                return Mock(text='cb({"iRet":0,"openid":"OPEN123","access_token":"TOKEN456"});')
            raise AssertionError(url)

        with patch("requests.Session.request", side_effect=reply):
            cookie = qq_connect_cookie(session, self.account["uin"])
        self.assertEqual(cookie, self.qc_cookie)
        self.assertEqual(len(urls), 2)
        self.assertTrue(has_web_grant({k: v for k, v in (part.split("=", 1) for part in cookie.split("; "))}))

    def test_qq_connect_cookie_without_ticket_never_requests(self):
        session = requests.Session()
        with patch("requests.Session.request") as request:
            self.assertEqual(qq_connect_cookie(session, self.account["uin"]), "")
        request.assert_not_called()

    def test_qq_connect_cookie_cancel_stops_before_exchange(self):
        session = requests.Session()
        session.cookies.set("p_skey", "graphkey", domain="graph.qq.com", path="/")
        stopped = Event()
        stopped.set()
        with patch("requests.Session.request") as request:
            self.assertEqual(qq_connect_cookie(session, self.account["uin"], stopped), "")
        request.assert_not_called()

    def test_web_cookie_header_strips_identity_for_qq_connect(self):
        self.assertEqual(web_cookie_header("uin=o123456; skey=old"), "uin=o123456; skey=old")
        self.assertEqual(web_cookie_header(self.qc_cookie),
                         f"acctype=qc; openid=OPEN123; access_token=TOKEN456; appid={QQ_CONNECT_APPID}")

    def test_ide_call_sends_qq_connect_params_and_clean_cookie(self):
        http = Mock()
        http.json.return_value = {"sIdeUrl": "comm.ams.game.qq.com/ide/",
                                  "flows": {"1": {"sIdeToken": "offline"}}}
        activity = IdeActivity(http, "phone", "", self.account, {"web_cookie": self.qc_cookie})
        http.json.return_value = {"jData": {"iRet": 0}}
        activity.call("1")
        kwargs = http.json.call_args_list[-1].kwargs
        self.assertEqual(kwargs["data"]["needGopenid"], "1")
        self.assertEqual(kwargs["data"]["isPreengage"], "1")
        self.assertNotIn("uin=", kwargs["headers"]["Cookie"])
        self.assertIn("access_token=TOKEN456", kwargs["headers"]["Cookie"])

    def test_role_query_sends_sams_params_for_qq_connect(self):
        http = Mock()
        http.request.return_value = Mock(is_redirect=False, text=(
            "var info={retCode:0,data:'result=0&msg=2|321 Other|111 Hero|',"
            "checkparam:'offline',md5str:'example'};"))
        session = {**self.account, "sPartition": "43", "sRoleId": "111"}
        default_role(http, session, self.qc_cookie)
        options = http.request.call_args.kwargs
        self.assertEqual(options["params"]["needGopenid"], "1")
        self.assertEqual(options["params"]["sAMSAccessToken"], "TOKEN456")
        self.assertEqual(options["params"]["sAMSAppOpenId"], "OPEN123")
        self.assertEqual(options["params"]["sAMSTargetAppId"], "1107991855")
        self.assertNotIn("uin=", options["headers"]["Cookie"])

    def test_verify_and_save_accept_qq_connect_without_skey(self):
        with patch.object(IdeActivity, "__init__", return_value=None), patch.object(
                IdeActivity, "query_binding") as query:
            verify_website(self.account, self.qc_cookie)
        query.assert_called_once()
        save_account_authorization(self.directory, self.qc_cookie)
        self.assertEqual(load_config(self.directory)["web_cookie"], self.qc_cookie)
        with patch("activity_login.verify_website") as verify:
            self.assertEqual(check_website(self.directory, self.qc_cookie), "已验证")
        verify.assert_called_once()
        self.assertEqual(self.status(), "已验证")

    def status(self):
        from activity_login import website_status
        return website_status(load_config(self.directory), self.result())

    def result(self):
        return read_json(self.directory / "result.json")

    def test_sync_website_prefers_qq_connect_candidate(self):
        with patch("qq_connect.qq_connect_cookie", return_value=self.qc_cookie) as connect, patch(
                "dual_login.website_cookie_from_session") as legacy, patch(
                "activity_login.verify_website"):
            self.assertTrue(sync_website(self.directory, "", lambda *_: None, Event()))
        connect.assert_called_once()
        legacy.assert_not_called()
        self.assertEqual(load_config(self.directory)["web_cookie"], self.qc_cookie)

    def test_sync_website_falls_back_to_skey_when_connect_empty(self):
        with patch("qq_connect.qq_connect_cookie", return_value=""), patch(
                "dual_login.website_cookie_from_session", return_value="uin=o123456; skey=web"), patch(
                "activity_login.verify_website"):
            self.assertTrue(sync_website(self.directory, "", lambda *_: None, Event()))
        self.assertEqual(load_config(self.directory)["web_cookie"], "uin=o123456; skey=web")
