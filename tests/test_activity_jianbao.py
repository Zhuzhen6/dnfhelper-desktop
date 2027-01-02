"""用本期公开任务结构模拟官方进度，禁止任何真实网络访问。"""
import json
import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl

import native_client
import requests

from activity_catalog import default_activities
from activity_config import (SHARED_FILE, initial_selection, load_config, save_shared_config)
from activity_http import ActivityError
from activity_jianbao import COMMUNITY, ENDPOINT, KEY, LIKE_TASK, MILESTONES, SHARE_TASK, TASKS, Treasure, interaction_status
from activity_runner import run_activities
from desktop_storage import read_json, write_json
from desktop_worker import run_worker


class _JianbaoCase(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}))
        self.clock = self.enterContext(patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 29)))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.path = self.root / "accounts" / ("a" * 32)
        self.session = {"uin": "123456", "userId": "42", "token": "test-only-token", "roleConfirmed": True,
                        "sPartition": "32", "areaId": "1", "sRoleId": "748", "uniqueRoleId": "10074"}
        write_json(self.path / "session.json", self.session)
        self.prefs = {**initial_selection(self.root, []), "enabled": [KEY]}
        save_shared_config(self.root, self.prefs)
        self.info = {"remainTimes": 0, "stone": 100, "usedTimes": 14, "gameInfo": None,
                     "taskList": [{"id": key, "status": 0} for key in TASKS],
                     "cumRewardList": [{"id": key, "status": 0, "conditionVal": count}
                                       for key, count in MILESTONES.items()]}
        self.share = next(row for row in self.info["taskList"] if row["id"] == SHARE_TASK)
        self.share.update(type="share", keys="share", refreshCycle="week", conditionVal=1)
        self.panel = Mock(return_value=True)
        self.calls = []
        self.send = self.enterContext(patch("activity_http.ActivityHttp.request", side_effect=self.respond))

    @staticmethod
    def response(data, **kwargs):
        reply = {"result": 0, "returnCode": 0, "data": data, **kwargs}
        body = json.dumps(reply).encode("utf-8")
        return Mock(is_redirect=False, text=body.decode("utf-8"), content=body)

    def respond(self, method, url, *, data):
        self.assertEqual(method, "POST")
        self.assertTrue(url.startswith(ENDPOINT))
        self.assertEqual(data["activityId"], "1064")
        self.assertEqual(data["originalRoleId"], self.session["sRoleId"])
        self.assertEqual(data["serverId"], self.session["sPartition"])
        self.assertEqual(data["token"], self.session["token"])
        self.assertNotIn("cookie", data)
        action = url.removeprefix(ENDPOINT)
        self.calls.append(action)
        if action == "getInfo":
            return self.response(self.info)
        if action == "taskComplete":
            self.panel.assert_called_once_with("3456")
            self.assertIs(self.panel.return_value, True)
            self.assertEqual(data["taskId"], SHARE_TASK)
            self.assertEqual(self.share["status"], 0)
            self.share["status"] = 1
            return self.response({})
        if action == "lottery":
            self.assertIsNone(self.info["gameInfo"])
            self.assertGreater(self.info["remainTimes"], 0)
            self.info["remainTimes"] -= 1
            self.info["usedTimes"] += 1
            self.info["stone"] += 30
            for item in self.info["cumRewardList"]:
                if item["conditionVal"] == self.info["usedTimes"]:
                    item["status"] = 1
            return self.response({"amount": 30, "stone": self.info["stone"], "remainTimes": self.info["remainTimes"]})
        if action == "pickUpTaskReward":
            task = next(t for t in self.info["taskList"] if t["id"] == data["taskId"])
            self.assertEqual(task["status"], 1)
            task["status"] = 2
            self.info["remainTimes"] += TASKS[task["id"]][1]
            return self.response({"rewardList": []})
        if action == "pickUpCumReward":
            reward = next(t for t in self.info["cumRewardList"] if t["id"] == data["rewardId"])
            self.assertEqual(reward["status"], 1)
            reward["status"] = 2
            return self.response({"pickupCount": 1})
        self.fail("不应尝试其他上报、发送消息、点赞、兑换灵石或发起挑战")

    def execute(self, **options):
        return run_activities(self.path, only=KEY, **options)


class JianbaoLikeTests(_JianbaoCase):
    def setUp(self):
        super().setUp()
        self.like = next(row for row in self.info["taskList"] if row["id"] == LIKE_TASK)
        self.like.update(type="dz_view", keys="like_count", refreshCycle="day", conditionVal=1)
        self.marker = self.path / "jianbao-like-2026-12-29.lock"
        self.first = {"momentId": "1001", "userId": "51", "gameId": "10014", "secret": "公开",
                      "topic": [{"id": 407206}], "isLike": 0}
        self.second = {**self.first, "momentId": "1002"}
        self.hot = {"list": [{"id": 407206, "momentList": [self.first]}]}
        self.circle = {"list": []}
        self.details = {"1001": self.first, "1002": self.second}
        self.submit = Mock(side_effect=self.acknowledge)

    def acknowledge(self, mid):
        self.like["status"] = 1
        return Mock(is_redirect=False, content=native_client.xxtea_encrypt(b'{"returnCode":0}'))

    def respond(self, method, url, *, data, headers=None):
        if url.startswith(ENDPOINT):
            return super().respond(method, url, data=data)
        self.assertTrue(url.startswith(COMMUNITY))
        self.assertEqual(method, "POST")
        action = url.removeprefix(COMMUNITY)
        if action == "moment/like":
            self.assertEqual(headers["content-type"], "application/octet-stream")
            self.assertIsInstance(data, bytes)
            self.assertNotIn(self.session["token"].encode(), data)
            data = dict(parse_qsl(native_client.xxtea_decrypt(data).decode("utf-8")))
        else:
            self.assertIsNone(headers)
            self.assertIsInstance(data, dict)
        for field in ("userId", "uin", "token"):
            self.assertEqual(data[field], self.session[field])
        self.assertEqual((data["gameId"], data["cGameId"]), ("10014", "1006"))
        self.assertFalse({"cookie", "activityId", "taskId"} & data.keys())
        self.calls.append(action)
        if action == "moment/hottopiclist":
            return self.response(self.hot)
        if action == "circle/momentlist":
            self.assertEqual(data["cleId"], "4716")
            return self.response(self.circle)
        if action == "moment/detail":
            return self.response(self.details[data["momentId"]])
        self.assertEqual(action, "moment/like")
        self.assertEqual((data["roleId"], data["type"]), (self.session["sRoleId"], "1"))
        self.assertTrue(self.marker.exists())
        return self.submit(data["momentId"])

    def test_full_run_likes_only_after_detail_and_recheck_then_claims_draws_and_takes_milestone(self):
        self.info["remainTimes"] = 1
        with patch("desktop_worker._include_diamond"):
            self.assertEqual(run_worker(self.path, "run", show_share=self.panel), 0)
        self.submit.assert_called_once_with("1001")
        self.assertEqual(self.calls, ["getInfo", "taskComplete", "getInfo", "moment/hottopiclist", "moment/detail",
                                      "getInfo", "moment/like", "getInfo"] + ["pickUpTaskReward", "getInfo"] * 2
                         + ["lottery", "getInfo"] * 5 + ["pickUpCumReward", "getInfo"])
        report = read_json(self.path / "result.json")
        self.assertEqual(report["jianbao_interactions"], {LIKE_TASK: 2, SHARE_TASK: 2})
        self.assertEqual(len(report["receipts"]), 8)
        self.assertEqual((self.info["usedTimes"], self.info["stone"], self.info["remainTimes"]), (19, 250, 0))
        self.assertEqual(self.marker.read_bytes(), b"")
        self.assertNotIn(self.session["token"], str(report) + (self.path / "current.log").read_text())
        self.calls.clear()
        self.execute(show_share=self.panel)
        self.assertEqual(self.calls, ["getInfo"])

    def test_list_says_unliked_but_detail_says_liked_uses_only_same_topic(self):
        self.details["1001"] = {**self.first, "isLike": 1}
        self.circle["list"] = [None, self.first, {**self.second, "momentId": "555", "topic": [{"id": 407207}]},
                               {**self.second, "momentId": "777", "isLike": 1}, self.second]
        save_shared_config(self.root, {**self.prefs, "jianbao_draw": False})
        self.assertEqual(self.execute()["jianbao_interactions"][LIKE_TASK], 2)
        self.submit.assert_called_once_with("1002")
        self.assertEqual(self.calls.count("moment/detail"), 2)
        self.assertEqual(self.info["remainTimes"], 1)
        self.assertNotIn("lottery", self.calls)

    def test_wrong_or_uncertain_detail_never_likes(self):
        for change in ({"isLike": 1}, {"isLike": False}, {"isLike": None}, {"secret": "私密"},
                       {"userId": "42"}, {"userId": None}, {"gameId": "1006"}, {"topic": None},
                       {"topic": [{"id": "407207"}]}, {"momentId": "2002"}):
            with self.subTest(change=change):
                self.details["1001"] = {**self.first, **change}
                result = self.execute()
                self.assertEqual(result["jianbao_interactions"][LIKE_TASK], 0)
                self.assertFalse(result.get("receipts"))
        self.submit.assert_not_called()
        self.assertFalse(self.marker.exists())

    def test_uses_second_circle_page_when_first_page_is_already_liked(self):
        self.hot = {"list": []}
        pages = []
        def next_page(method, url, *, data, **options):
            if url.endswith("/momentlist"):
                pages.append(data["page"])
                item = {**self.first, "isLike": 1} if len(pages) == 1 else self.second
                self.circle = {"list": [item], "hasMore": 1}
            return self.respond(method, url, data=data, **options)
        self.send.side_effect = next_page
        self.execute()
        self.assertEqual(pages, ["", "2"])
        self.submit.assert_called_once_with("1002")

    def test_duplicate_pages_are_bounded_and_never_retry_same_detail(self):
        self.details["1001"] = {**self.first, "isLike": 1}
        self.circle = {"list": [self.first], "hasMore": 1}
        self.execute()
        self.assertEqual(self.calls.count("moment/detail"), 1)
        self.assertEqual(self.calls.count("circle/momentlist"), 3)
        self.submit.assert_not_called()

    def test_denied_community_request_still_collects_available_rewards(self):
        self.share["status"] = 1
        def unavailable(*args, **kwargs):
            if args[1].startswith(COMMUNITY):
                raise ActivityError("HTTP 401")
            return self.respond(*args, **kwargs)
        self.send.side_effect = unavailable
        result = self.execute()
        self.assertFalse(result["auth_expired"])
        self.assertEqual(result["jianbao_interactions"], {LIKE_TASK: 0, SHARE_TASK: 2})
        self.assertEqual(self.calls.count("lottery"), 3)
        self.assertFalse(self.marker.exists())
        self.submit.assert_not_called()

    def test_no_topic_or_invalid_list_does_not_block_other_claims(self):
        self.hot = {"list": None}
        self.circle["list"] = [None, {}, {**self.first, "momentId": "0"}, {**self.first, "topic": []}]
        self.info["taskList"][0]["status"] = 1
        result = self.execute()
        self.assertEqual(self.calls.count("pickUpTaskReward"), 1)
        self.assertEqual(self.calls.count("lottery"), 1)
        self.assertEqual(result["jianbao_interactions"][LIKE_TASK], 0)
        self.assertNotIn("moment/detail", self.calls)
        self.submit.assert_not_called()

    def test_only_this_daily_like_task_and_never_visit_or_changed_metadata(self):
        self.info["taskList"][1].update(type="click_jump", keys="like_count", refreshCycle="day", conditionVal=1)
        for field, value in (("keys", "share"), ("type", "click_jump"), ("conditionVal", True), ("conditionVal", 2),
                             ("refreshCycle", "week"), ("status", 2), ("status", 3), ("status", 9)):
            with self.subTest(field=field, value=value), patch.dict(self.like, {field: value}):
                self.calls.clear()
                self.execute()
                self.assertEqual(self.calls, ["getInfo"])
        self.like["status"] = 1
        self.assertEqual(self.execute()["jianbao_interactions"][LIKE_TASK], 2)
        self.assertNotIn("moment/hottopiclist", self.calls)
        self.submit.assert_not_called()

    def test_disabled_check_and_recovery_do_not_read_or_write_community(self):
        save_shared_config(self.root, {**self.prefs, "jianbao_like": False})
        self.assertEqual(run_worker(self.path, "run:" + KEY), 0)
        save_shared_config(self.root, self.prefs)
        self.execute(check_only=True)
        self.assertEqual(run_worker(self.path, "recover"), 0)
        self.assertEqual(self.calls, ["getInfo"] * 3)
        self.assertFalse(self.marker.exists())

    def test_manual_collect_prevents_double_like_even_if_followed_by_scheduled_run(self):
        self.assertEqual(run_worker(self.path, "run:jianbao26:collect", show_share=self.panel), 0)
        self.execute()
        self.like["status"] = 1
        self.execute(collect_only=True, show_share=self.panel)
        self.assertEqual(self.calls[:2], ["getInfo", "getInfo"])
        self.assertEqual(self.calls.count("lottery"), 1)
        self.panel.assert_not_called()
        self.submit.assert_not_called()
        with self.assertRaises(ActivityError):
            run_activities(self.path, collect_only=True)

    def test_same_day_uncertain_result_survives_restart_and_next_day_allows_one(self):
        self.submit.side_effect = requests.Timeout(self.session["token"])
        self.assertEqual(run_worker(self.path, "run:" + KEY), 0)
        self.assertEqual(self.calls[-3:], ["moment/like", "getInfo", "getInfo"])
        self.assertNotIn(self.session["token"], (self.path / "current.log").read_text())
        (self.path / "result.json").unlink()
        self.calls.clear()
        self.assertFalse(self.execute().get("receipts"))
        self.assertEqual(self.calls, ["getInfo"])
        self.clock.return_value = datetime(2026, 12, 30)
        self.marker = self.path / "jianbao-like-2026-12-30.lock"
        self.submit.side_effect = self.acknowledge
        self.assertEqual(self.execute()["jianbao_interactions"][LIKE_TASK], 2)
        self.assertEqual(self.submit.call_count, 2)

    def test_like_response_alone_never_grants_progress_or_triggers_task_complete(self):
        self.submit.side_effect = None
        self.submit.return_value = self.response({})
        result = self.execute()
        self.assertEqual(result["jianbao_interactions"][LIKE_TASK], 0)
        self.assertEqual(self.calls[-3:], ["moment/like", "getInfo", "getInfo"])
        self.assertFalse(result.get("receipts"))
        self.like["status"] = 1
        self.assertEqual(self.execute()["jianbao_interactions"][LIKE_TASK], 2)
        self.assertNotIn("taskComplete", self.calls)
        self.submit.assert_called_once()

    def test_delayed_like_progress_rechecks_once_without_a_second_like(self):
        def delayed(*args, **kwargs):
            if self.calls[-2:] == ["moment/like", "getInfo"]:
                self.like["status"] = 1
            return self.respond(*args, **kwargs)
        self.send.side_effect = delayed
        self.submit.side_effect = None
        self.submit.return_value = self.response({})
        result = self.execute()
        self.assertEqual(result["jianbao_interactions"][LIKE_TASK], 2)
        self.assertEqual(self.calls.count("pickUpTaskReward"), 1)
        self.assertEqual(self.calls.count("lottery"), 1)
        self.submit.assert_called_once()

    def test_missing_response_after_real_progress_claims_only_after_server_confirmation(self):
        def dropped_reply(mid):
            self.acknowledge(mid)
            raise requests.Timeout()
        self.submit.side_effect = dropped_reply
        result = self.execute()
        self.assertEqual(result["jianbao_interactions"][LIKE_TASK], 2)
        self.assertEqual(self.calls.count("pickUpTaskReward"), 1)
        self.assertEqual(self.calls.count("lottery"), 1)
        self.assertEqual(self.calls[self.calls.index("moment/like") + 1], "getInfo")
        self.submit.assert_called_once()

    def test_failed_pre_submit_recheck_never_likes_or_uses_old_info(self):
        self.info["remainTimes"] = 1
        def outdated(*args, **kwargs):
            if args[1] == ENDPOINT + "getInfo" and "moment/detail" in self.calls:
                return self.response({**self.info, "taskList": []})
            return self.respond(*args, **kwargs)
        self.send.side_effect = outdated
        self.assertTrue(self.execute()["pending"])
        self.assertNotIn("lottery", self.calls)
        self.submit.assert_not_called()

    def test_auth_and_rate_limits_stop_without_automatic_login_or_retry(self):
        for day, code in enumerate((-30003, 429), 29):
            self.clock.return_value = datetime(2026, 12, day)
            self.marker = self.path / f"jianbao-like-2026-12-{day}.lock"
            self.submit.side_effect = None
            self.submit.return_value = self.response({}, returnCode=code, returnMsg=self.session["token"])
            renew = Mock()
            result = self.execute(renew=renew)
            self.assertEqual(result["auth_expired"], code == -30003)
            self.assertTrue(result["pending"])
            self.assertNotIn(self.session["token"], str(result))
            self.assertFalse(result["recoverable"] or result.get("receipts"))
            self.assertEqual(self.calls[-1], "moment/like")
            renew.assert_not_called()

    def test_progress_updated_during_detail_skips_like(self):
        def progress(*args, **kwargs):
            if args[1].endswith("/detail"):
                self.like["status"] = 1
            return self.respond(*args, **kwargs)
        self.send.side_effect = progress
        self.assertEqual(self.execute()["jianbao_interactions"][LIKE_TASK], 2)
        self.submit.assert_not_called()

    def test_concurrent_submission_or_session_setting_and_day_changes(self):
        for case in ("parallel", "account", "disabled", "midnight"):
            with self.subTest(case=case):
                def change(*args, **kwargs):
                    if args[1].endswith("/detail"):
                        if case == "parallel":
                            self.marker.touch(exist_ok=False)
                        elif case == "account":
                            write_json(self.path / "session.json", {**self.session, "uin": "765432"})
                        elif case == "disabled":
                            save_shared_config(self.root, {**self.prefs, "jianbao_like": False})
                        else:
                            self.clock.return_value = datetime(2026, 12, 30)
                    return self.respond(*args, **kwargs)
                self.send.side_effect = change
                result = self.execute()
                self.assertEqual(bool(result["pending"]), case != "parallel")
                self.submit.assert_not_called()
                self.marker.unlink(missing_ok=True)
                write_json(self.path / "session.json", self.session)
                save_shared_config(self.root, self.prefs)

    def test_refresh_and_second_account_use_only_current_login_and_independent_markers(self):
        def renew():
            self.session["token"] = "refreshed"
            write_json(self.path / "session.json", self.session)
            return self.session
        def expired(*args, **kwargs):
            if self.send.call_count == 1:
                return self.response({}, returnCode=-30003)
            return self.respond(*args, **kwargs)
        self.send.side_effect = expired
        self.assertEqual(self.execute(renew=renew)["jianbao_interactions"][LIKE_TASK], 2)
        self.like["status"] = 0
        self.path = self.root / "accounts" / ("b" * 32)
        self.marker = self.path / self.marker.name
        self.session.update(uin="654321", userId="73", token="second", sRoleId="501")
        write_json(self.path / "session.json", self.session)
        self.assertEqual(self.execute()["jianbao_interactions"][LIKE_TASK], 2)
        self.assertEqual(self.submit.call_count, 2)


class JianbaoTests(_JianbaoCase):
    def test_weekly_share_requires_confirmation_then_claims_and_draws_once(self):
        self.info["usedTimes"] = 0
        self.assertEqual(run_worker(self.path, "run:" + KEY, show_share=self.panel), 0)
        result = read_json(self.path / "result.json")
        self.assertEqual(result["jianbao_interactions"], {LIKE_TASK: 0, SHARE_TASK: 2})
        self.assertEqual(len(result["receipts"]), 4)
        self.assertIn("+3 帖", result["receipts"][0])
        self.assertEqual((self.info["remainTimes"], self.info["usedTimes"]), (0, 3))
        self.assertEqual(self.calls, ["getInfo", "taskComplete", "getInfo", "pickUpTaskReward", "getInfo"]
                         + ["lottery", "getInfo"] * 3)
        self.calls.clear()
        self.assertFalse(self.execute(show_share=self.panel).get("receipts"))
        self.panel.assert_called_once_with("3456")
        self.assertEqual(self.calls, ["getInfo"])

    def test_weekly_share_can_keep_all_three_tickets(self):
        save_shared_config(self.root, {**self.prefs, "jianbao_draw": False})
        result = self.execute(show_share=self.panel)
        self.assertEqual(len(result["receipts"]), 1)
        self.assertEqual(self.info["remainTimes"], 3)
        self.assertNotIn("lottery", self.calls)

    def test_share_disabled_read_only_recovery_or_panel_not_shown(self):
        save_shared_config(self.root, {**self.prefs, "jianbao_share": False})
        self.assertEqual(run_worker(self.path, "run:" + KEY, show_share=self.panel), 0)
        save_shared_config(self.root, self.prefs)
        self.assertEqual(run_worker(self.path, "recover", show_share=self.panel), 0)
        self.execute(check_only=True, show_share=self.panel)
        self.panel.assert_not_called()
        for shown in (False, "yes", 1, None):
            self.panel.reset_mock()
            self.panel.return_value = shown
            result = self.execute(show_share=self.panel)
            self.panel.assert_called_once_with("3456")
            self.assertFalse(result.get("receipts"))
            self.assertEqual(result["jianbao_interactions"][SHARE_TASK], 0)
        self.assertEqual(self.calls, ["getInfo"] * 7)

    def test_share_skips_changed_conditions_and_nonzero_status(self):
        for field, value in (("type", "dz_view"), ("keys", "like_count"), ("refreshCycle", "day"),
                             ("conditionVal", 2), ("conditionVal", True), ("conditionVal", 1.0),
                             ("status", 2), ("status", 3), ("status", 9)):
            with self.subTest(field=field, value=value), patch.dict(self.share, {field: value}):
                self.calls.clear()
                self.execute(show_share=self.panel)
                self.assertEqual(self.calls, ["getInfo"])
        self.share["status"] = 1
        self.assertEqual(self.execute(show_share=self.panel)["jianbao_interactions"][SHARE_TASK], 2)
        self.assertNotIn("taskComplete", self.calls)
        self.panel.assert_not_called()

    def test_share_unconfirmed_or_timeout_does_not_retry_or_award(self):
        for replies in ([self.response({}), self.response(self.info)],
                        [requests.Timeout()], [self.response({}), requests.Timeout()]):
            with self.subTest(replies=replies):
                self.send.reset_mock()
                self.panel.reset_mock()
                self.send.side_effect = [self.response(self.info), *replies]
                result = self.execute(show_share=self.panel)
                self.panel.assert_called_once_with("3456")
                actions = [c.args[1].removeprefix(ENDPOINT) for c in self.send.call_args_list]
                self.assertEqual(actions, ["getInfo", "taskComplete"] + ["getInfo"] * (len(replies) - 1))
                self.assertFalse(result.get("receipts"))
                if isinstance(replies[-1], requests.Timeout):
                    self.assertTrue(result["pending"])
                    self.assertFalse(result["recoverable"])
                else:
                    self.assertEqual(result["jianbao_interactions"][SHARE_TASK], 0)

    def test_task_complete_rejects_likes_and_unexpected_fields(self):
        http = Mock()
        client = Treasure(http, self.session)
        for params in ({}, {"taskId": LIKE_TASK}, {"taskId": SHARE_TASK, "other": True}):
            with self.subTest(params=params), self.assertRaises(ActivityError):
                client.call("taskComplete", **params)
        http.request.assert_not_called()

    def test_interaction_state_in_task_details_and_log(self):
        indexed = {row["id"]: row for row in reversed(self.info["taskList"])}
        self.assertEqual(interaction_status({"taskList": indexed}), {LIKE_TASK: 0, SHARE_TASK: 0})
        self.assertEqual(run_worker(self.path, "run:" + KEY), 0)
        result = read_json(self.path / "result.json")
        self.assertEqual(result["jianbao_interactions"], {LIKE_TASK: 0, SHARE_TASK: 0})
        log = (self.path / "current.log").read_text(encoding="utf-8")
        self.assertNotIn("[登仙录·鉴宝] 完成", log)
        self.assertIn("明渊鉴宝", log)
        self.assertEqual(result["jianbao_day"], "2026-12-29")
        self.assertEqual(result["activities"][0]["status"], "待点赞、待分享")
        for key, status in ((LIKE_TASK, "待点赞"), (SHARE_TASK, "待分享")):
            label = TASKS[key][0]
            self.assertIn({"action": label, "result": status}, result["activity_tasks"][KEY])
            self.assertIn(f"{label}  {status}", log)
        self.assertEqual(self.calls, ["getInfo"])
        self.assertFalse(result.get("receipts"))

    def test_other_reads_preserve_today_like_guide_only(self):
        from desktop_worker import save_summary
        from desktop_jianbao_share import needs_like
        self.assertEqual(run_worker(self.path, "run:" + KEY), 0)
        for day, expected in (("2026-12-29", True), ("2026-12-30", False)):
            summary = {"activities": [{"id": "chronicle"}], "recovery_day": day, "web_auth_fingerprint": ""}
            save_summary(self.path, summary, "details")
            saved = read_json(self.path / "result.json")
            self.assertEqual(needs_like(saved), expected)

    def test_interactions_ready_after_draw_and_milestone_each_claimed_once(self):
        self.info.update(usedTimes=13, remainTimes=1)

        def progress(method, url, *, data):
            response = self.respond(method, url, data=data)
            if url.endswith("/lottery") and self.info["usedTimes"] == 14:
                self.info["taskList"][2]["status"] = 1
            elif url.endswith("/pickUpCumReward"):
                self.info["taskList"][3]["status"] = 1
            return response

        self.send.side_effect = progress
        result = self.execute()
        self.assertFalse(result["pending"])
        self.assertEqual(result["jianbao_interactions"], {LIKE_TASK: 2, SHARE_TASK: 2})
        self.assertEqual(self.calls.count("lottery"), 5)
        self.assertEqual(self.calls.count("pickUpTaskReward"), 2)
        self.assertEqual(self.calls.count("pickUpCumReward"), 1)
        self.assertEqual(self.info["remainTimes"], 0)
        self.assertEqual(len(result["receipts"]), 8)
        for key in (LIKE_TASK, SHARE_TASK):
            label, bonus = TASKS[key]
            self.assertEqual([r["result"] for r in result["activity_tasks"][KEY] if r["action"] == label],
                             [f"+{bonus} 帖"])

    def test_late_like_after_share_keeps_tickets_when_draw_disabled(self):
        save_shared_config(self.root, {**self.prefs, "jianbao_draw": False})
        self.info["taskList"][3]["status"] = 1

        def progress(method, url, *, data):
            response = self.respond(method, url, data=data)
            if data.get("taskId") == SHARE_TASK:
                self.info["taskList"][2]["status"] = 1
            return response

        self.send.side_effect = progress
        self.assertFalse(self.execute(check_only=True).get("receipts"))
        self.assertEqual(self.calls, ["getInfo"])
        result = self.execute()
        self.assertEqual(self.calls.count("pickUpTaskReward"), 2)
        self.assertEqual(self.info["remainTimes"], 4)
        self.assertNotIn("lottery", self.calls)
        self.assertEqual(len(result["receipts"]), 2)

    def test_recovery_does_not_loop_on_late_interaction_or_consume(self):
        self.assertEqual(run_worker(self.path, "run:" + KEY), 0)
        self.info["taskList"][3]["status"] = 1

        def progress(method, url, *, data):
            response = self.respond(method, url, data=data)
            if data.get("taskId") == SHARE_TASK:
                self.info["taskList"][2]["status"] = 1
            return response

        self.send.side_effect = progress
        self.assertEqual(run_worker(self.path, "recover"), 0)
        result = read_json(self.path / "result.json")
        self.assertEqual(result["jianbao_interactions"], {LIKE_TASK: 1, SHARE_TASK: 2})
        self.assertEqual(result["recoverable"], [KEY])
        self.assertEqual(self.info["remainTimes"], 3)
        self.assertEqual(self.calls, ["getInfo", "getInfo", "pickUpTaskReward", "getInfo"])

    def test_late_progress_never_repeats_a_confirmed_claim(self):
        self.info.update(usedTimes=14, remainTimes=1)

        def progress(method, url, *, data):
            response = self.respond(method, url, data=data)
            if url.endswith("/lottery"):
                self.info["taskList"][2]["status"] = 1
            return response

        self.send.side_effect = progress
        result = self.execute()
        self.assertEqual(self.calls.count("pickUpTaskReward"), 1)
        self.assertEqual(self.calls.count("lottery"), 2)
        self.assertEqual(len(result["receipts"]), 4)
        self.assertTrue(result["pending"])
        self.assertFalse(result["recoverable"])
        self.assertNotIn("jianbao_interactions", result)

    def test_auto_claim_draw_to_zero_and_take_new_milestone_once(self):
        for task in self.info["taskList"]:
            task["status"] = 1
        result = self.execute()
        self.assertFalse(result["pending"] or result["recoverable"])
        self.assertEqual(len(result["receipts"]), 4 + 8 + 1)
        self.assertEqual((self.info["remainTimes"], self.info["usedTimes"], self.info["stone"]), (0, 22, 340))
        self.assertEqual(self.calls.count("lottery"), 8)
        self.assertEqual(self.info["cumRewardList"][0]["status"], 2)
        self.assertNotIn(self.session["token"], str(result))
        self.calls.clear()
        self.assertFalse(self.execute().get("receipts"))
        self.assertEqual(self.calls, ["getInfo"])

    def test_check_only_and_disabled_draw_never_consume(self):
        self.info["taskList"][1]["status"] = 1
        self.info.update(usedTimes=105, remainTimes=5)
        for row in self.info["cumRewardList"]:
            row["status"] = 1
        check = self.execute(check_only=True)
        self.assertEqual(self.calls, ["getInfo"])
        self.assertFalse(check.get("receipts"))
        save_shared_config(self.root, {**self.prefs, "jianbao_draw": False})
        result = self.execute()
        self.assertEqual(len(result["receipts"]), 5)
        self.assertEqual(self.info["remainTimes"], 8)
        self.assertEqual(self.calls.count("pickUpCumReward"), 4)
        self.assertNotIn("lottery", self.calls)

    def test_worker_full_single_and_recovery_only_claim_after_real_progress(self):
        with patch("desktop_worker._include_diamond"):
            self.assertEqual(run_worker(self.path, "run"), 0)
        self.assertEqual(read_json(self.path / "result.json")["recoverable"], [KEY])
        self.info["taskList"][0]["status"] = 1
        self.assertEqual(run_worker(self.path, "recover"), 0)
        self.assertEqual(self.info["remainTimes"], 1)
        self.assertNotIn("lottery", self.calls)
        self.assertEqual(run_worker(self.path, "run:" + KEY), 0)
        self.assertEqual(self.info["remainTimes"], 0)
        saved = read_json(self.path / "result.json")
        self.assertEqual(len(saved["receipts"]), 2)
        self.assertIn("130 灵石", str(saved["activity_tasks"][KEY]))
        self.assertNotIn(self.session["token"], (self.path / "current.log").read_text(encoding="utf-8"))
        self.assertEqual(self.calls.count("pickUpTaskReward"), 1)

    def test_no_draw_during_unfinished_challenge(self):
        self.info.update(gameInfo={"stage": "pick"}, remainTimes=2)
        result = self.execute()
        self.assertEqual(self.calls, ["getInfo"])
        self.assertIn("挑战未结束", str(result["activity_tasks"]))
        self.assertFalse(result.get("receipts"))

    def test_indeterminate_draw_stops_without_replay_or_false_receipt(self):
        self.info["remainTimes"] = 3
        for result in (requests.Timeout(), self.response({"amount": 30}),
                       self.response({"amount": 30, "remainTimes": 2, "stone": 130})):
            with self.subTest(result=result):
                self.send.reset_mock()
                self.send.side_effect = [self.response(self.info), result, self.response(self.info)]
                summary = self.execute()
                self.assertTrue(summary["pending"])
                self.assertFalse(summary.get("receipts") or summary["recoverable"])
                self.assertEqual(sum(c.args[1].endswith("/lottery") for c in self.send.call_args_list), 1)

    def test_no_receipt_for_stale_task_or_milestone_after_claim(self):
        for field in ("taskList", "cumRewardList"):
            with self.subTest(field=field):
                self.info.update(usedTimes=15)
                self.info[field][0]["status"] = 1
                self.send.side_effect = [self.response(self.info), self.response({}), self.response(self.info)]
                summary = self.execute()
                self.assertTrue(summary["pending"])
                self.assertFalse(summary.get("receipts") or summary["recoverable"])
                self.info[field][0]["status"] = 0

    def test_invalid_role_or_closed_activity_blocks_request(self):
        for change in ({"roleConfirmed": False}, {"sRoleId": ""}, {"areaId": None}):
            write_json(self.path / "session.json", {**self.session, **change})
            self.assertTrue(self.execute()["pending"])
        self.clock.return_value = datetime(2027, 1, 25)
        with self.assertRaises(ActivityError):
            self.execute()
        self.send.assert_not_called()

    def test_midnight_and_rate_limit_stop_before_more_draws(self):
        self.info["remainTimes"] = 3
        def midnight(*args, **kwargs):
            self.clock.return_value = datetime(2026, 12, 30)
            return self.respond(*args, **kwargs)
        self.send.side_effect = midnight
        self.assertIn("跨天", str(self.execute()["pending"]))
        self.assertEqual(self.calls, ["getInfo"])
        self.send.side_effect = [self.response(self.info), self.response({}, returnCode=429)]
        result = self.execute()
        self.assertIn("429", str(result["pending"]))
        self.assertFalse(result.get("receipts") or result["recoverable"])
        self.assertEqual(self.send.call_count, 3)

    def test_auth_error_redacted_and_invalid_snapshot_never_draws(self):
        self.send.side_effect = None
        self.send.return_value = self.response({}, returnCode=-30003, returnMsg=self.session["token"])
        result = self.execute()
        self.assertTrue(result["auth_expired"])
        self.assertNotIn(self.session["token"], str(result))
        for change in ({"remainTimes": True}, {"remainTimes": -1}, {"remainTimes": 999},
                       {"taskList": []}, {"cumRewardList": [{}] * 4}, {"stone": "0"}):
            self.send.return_value = self.response({**self.info, **change})
            self.assertTrue(self.execute()["pending"])
        self.assertTrue(all(c.args[1].endswith("/getInfo") for c in self.send.call_args_list))

    def test_single_renews_only_first_query_then_collects_once_with_new_session(self):
        write_json(self.path / "result.json", {"auth_expired": True})
        self.info["usedTimes"] = 9
        self.info["taskList"][2]["status"] = 1
        self.share["status"] = 2
        expired = self.response({}, returnCode=-30003)

        def first_expired(*args, **kwargs):
            if self.send.call_count == 1:
                self.assertEqual(args[1], ENDPOINT + "getInfo")
                return expired
            return self.respond(*args, **kwargs)

        def login(path, *, assistant_only):
            self.assertTrue(assistant_only)
            self.assertEqual(path, self.path)
            self.session["token"] = "new-offline-token"
            write_json(path / "session.json", self.session)
            return 0

        self.send.side_effect = first_expired
        with patch("desktop_login.run_login", side_effect=login) as renew:
            self.assertEqual(run_worker(self.path, "run:" + KEY, show_share=self.panel), 0)
        renew.assert_called_once()
        self.panel.assert_not_called()
        self.assertEqual(self.calls, ["getInfo", "pickUpTaskReward", "getInfo", "lottery", "getInfo"])
        saved = read_json(self.path / "result.json")
        self.assertFalse(saved.get("auth_expired"))
        self.assertEqual(saved["jianbao_interactions"], {LIKE_TASK: 2, SHARE_TASK: 2})
        self.assertEqual(self.info["usedTimes"], 10)
        self.assertEqual(len(saved["receipts"]), 2)

    def test_cancel_wrong_identity_changed_date_or_preferences_never_continue(self):
        self.send.side_effect = None
        self.send.return_value = self.response({}, result=-30003)
        for case in ("cancel", "uin", "sRoleId", "userId", "roleConfirmed", "midnight", "disabled", "no_draw"):
            with self.subTest(case=case):
                self.clock.return_value = datetime(2026, 12, 29)
                write_json(self.path / "session.json", self.session)
                save_shared_config(self.root, self.prefs)
                self.send.reset_mock()

                def login(path, *, assistant_only):
                    if case == "cancel":
                        return 4
                    if case == "midnight":
                        self.clock.return_value = datetime(2026, 12, 30)
                    elif case in ("disabled", "no_draw"):
                        change = {"enabled": []} if case == "disabled" else {"jianbao_draw": False}
                        save_shared_config(self.root, {**self.prefs, **change})
                    else:
                        write_json(path / "session.json", {**self.session, case: False if case == "roleConfirmed" else "9"})
                    return 0

                with patch("desktop_login.run_login", side_effect=login) as renew:
                    self.assertEqual(run_worker(self.path, "run:" + KEY, show_share=self.panel), 1)
                renew.assert_called_once()
                self.send.assert_called_once()
                self.panel.assert_not_called()
                self.assertFalse(read_json(self.path / "result.json").get("receipts"))

    def test_no_login_for_scheduled_checks_recovery_or_mid_claim_expiration(self):
        expired = self.response({}, returnCode=-30003)
        write_json(self.path / "result.json", {"recoverable": [KEY], "recovery_day": "2026-12-29"})
        self.send.side_effect = None
        self.send.return_value = expired
        with patch("desktop_login.run_login", return_value=0) as renew, patch("desktop_worker._include_diamond"):
            for action in ("recover", "check", "run"):
                self.assertEqual(run_worker(self.path, action), 1)
            self.info["taskList"][2]["status"] = 1
            self.send.reset_mock()
            self.send.side_effect = [self.response(self.info), expired]
            self.assertEqual(run_worker(self.path, "run:" + KEY), 1)
            self.assertEqual([c.args[1] for c in self.send.call_args_list],
                             [ENDPOINT + "getInfo", ENDPOINT + "pickUpTaskReward"])
            renew.assert_not_called()
            self.send.reset_mock()
            self.send.side_effect = [expired, expired]
            self.assertEqual(run_worker(self.path, "run:" + KEY), 1)
            renew.assert_called_once()
            self.assertEqual(self.send.call_count, 2)
            self.assertTrue(read_json(self.path / "result.json")["auth_expired"])

    def test_v050_shared_preferences_migrate_once_without_changing_other_choices(self):
        previous = {"enabled": ["dxl26"], "known": ["dxl26", "phone"], "lottery": False,
                    "xinyue_auto_team": False, "chronicle_auto_pair": True}
        path = self.root / SHARED_FILE
        write_json(path, previous, secret=True)
        contents = path.read_bytes()
        preferences = initial_selection(self.root, [])
        self.assertTrue(preferences["jianbao_draw"])
        self.assertEqual(preferences["enabled"], ["dxl26", KEY])
        self.assertFalse(preferences["lottery"] or preferences["xinyue_auto_team"])
        self.assertEqual(path.read_bytes(), contents)
        save_shared_config(self.root, {**preferences, "enabled": ["dxl26"], "jianbao_draw": False})
        self.assertEqual(load_config(self.path)["enabled"], ["dxl26"])
        self.assertFalse(load_config(self.path)["jianbao_draw"])
        with self.assertRaises(ValueError):
            save_shared_config(self.root, {**preferences, "jianbao_draw": 1})

    def test_old_personal_default_and_custom_list(self):
        (self.root / SHARED_FILE).unlink()
        old = [key for key in default_activities() if key != KEY]
        path = self.path / "activity_settings.json"
        write_json(path, {"version": 2, "enabled": old, "known": []})
        self.assertIn(KEY, load_config(self.path)["enabled"])
        write_json(path, {"version": 2, "enabled": ["phone"], "known": ["phone", "forum"]})
        self.assertEqual(load_config(self.path)["enabled"], ["phone"])
