"""针对官网四项活动的离线补领和领取回执。"""
from unittest import TestCase
from unittest.mock import Mock, call, patch

import requests

from activity_http import ActivityError, WebAuthError
from activity_ide import DXL_VOLUMES, IDE_ACTIVITIES, IdeActivity


class IdeRecoveryTests(TestCase):
    def setUp(self):
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.enterContext(patch("activity_ide.visit_guide", side_effect=AssertionError("禁止浏览")))

    def prepare(self, key, *replies):
        http = Mock()
        http.json.return_value = {}
        self.activity = IdeActivity(http, key, "", {"uin": "123456"},
                                    {"web_cookie": "uin=o123456; skey=mock", "lottery": True})
        self.activity.call = Mock(side_effect=replies)
        self.activity.query_binding = Mock(return_value=("1", "2"))
        self.activity.check_role = Mock(return_value=("1", "2"))
        self.summary = {"actions": [], "pending": [], "receipts": []}

    def execute(self):
        self.activity.recover(self.summary)
        self.activity.query_binding.assert_called_once_with()
        self.activity.check_role.assert_not_called()
        return self.activity.call.call_args_list

    def test_missing_binding_blocks_every_reward_and_does_not_bind(self):
        for key in IDE_ACTIVITIES:
            self.prepare(key)
            self.activity.query_binding.return_value = None
            with self.assertRaisesRegex(ActivityError, "尚未绑定角色"):
                self.activity.recover(self.summary)
            self.activity.call.assert_not_called()
            self.activity.check_role.assert_not_called()
            self.assertFalse(self.summary["receipts"])

    def test_phone_rechecks_free_gifts_and_records_only_confirmed_changes(self):
        before = {"bindFlag": "0", "isGetReward": 0, "isMonthDo": "0", "iIntegral": 5}
        after = {"bindFlag": 0, "isGetReward": "1", "isMonthDo": 1, "iIntegral": "6"}
        for recover in (False, True):
            self.prepare("phone", before, {"iRet": 0}, {"iRet": 0}, after)
            if recover:
                self.execute()
            else:
                self.activity.run(self.summary, False)
            self.assertEqual(self.activity.call.call_args_list,
                             [call("414203"), call("415395"), call("415262"), call("414203")])
            self.assertEqual(self.summary["assets"], {"phone_points": 6})
            self.assertEqual(self.summary["receipts"], ["领取首次绑定奖励", "领取本月积分"])
        self.prepare("phone", after)
        self.assertEqual(self.execute(), [call("414203")])
        self.assertFalse(self.summary["receipts"])

    def test_phone_limit_or_unclear_state_never_exchanges_or_resubmits(self):
        before = {"bindFlag": "0", "isGetReward": 1, "isMonthDo": 0, "iIntegral": 6}
        self.prepare("phone", before)
        self.assertEqual(self.execute(), [call("414203")])
        self.assertTrue(self.summary["needs_recovery"])
        for item in ({**before, "bindFlag": 1}, {**before, "iIntegral": None}, {**before, "iIntegral": -1}):
            self.prepare("phone", item)
            with self.assertRaises(ActivityError):
                self.execute()
            self.activity.call.assert_called_once_with("414203")
        ready = {**before, "iIntegral": 1}
        for reply in (requests.Timeout(), {"iRet": 0}):
            self.prepare("phone", ready, reply, ready)
            self.assertEqual(self.execute(), [call("414203"), call("415262"), call("414203")])
            self.assertFalse(self.summary["receipts"])
            self.assertTrue(self.summary["needs_recovery"])
        self.prepare("phone", ready, {"iRet": 0}, {**ready, "isMonthDo": 1})
        self.execute()
        self.assertFalse(self.summary["receipts"])

    def test_festival_only_claims_ready_news_web_daily_and_distinct_milestones(self):
        state = {"sGreetingStatus": "claimable", "sDailyAbyssStatus": "claimable", "iLotteryChance": 15,
                 "recoveryList": [{"sTaskKey": "recovery1", "sStatus": "claimable"},
                                  {"sTaskKey": "recovery2", "sStatus": "claimable"}],
                 "cumulativeList": [{"sLevelKey": k, "sStatus": "claimable"} for k in (3, 6, 6, 7)]}
        self.prepare("festival26", {"result": state}, *[{"iRet": 0}] * 5)
        self.assertEqual(self.execute(), [call("646565"), call("646567"), call("646570", sTaskKey="recovery2"),
                                          call("646569", sTaskKey="recovery1"),
                                          call("646571", sLevelKey="3"), call("646571", sLevelKey="6")])
        self.assertEqual(self.summary["receipts"],
                         ["每日活跃奖励", "网页补签", "助手资讯补签", "累计抽奖 3 次", "累计抽奖 6 次"])
        self.assertFalse(self.summary.get("needs_recovery"))

    def test_festival_does_not_submit_unfinished_news_or_repeat_lottery(self):
        state = {"sGreetingStatus": "claimed", "sDailyAbyssStatus": "to_complete", "iLotteryChance": 7,
                 "recoveryList": [{"sTaskKey": "recovery1", "sStatus": "to_complete"},
                                  {"sTaskKey": "recovery2", "sStatus": "to_complete"}],
                 "cumulativeList": [{"sStatus": "claimed"}]}
        self.prepare("festival26", {"result": state})
        self.assertEqual(self.execute(), [call("646565")])
        self.assertTrue(self.summary["needs_recovery"])
        self.prepare("festival26", {"result": {**state, "recoveryList": [], "iLotteryChance": 0}})
        self.activity.run(self.summary, False)
        self.assertTrue(self.summary["needs_recovery"])

    def test_festival_recovery_rechecks_unchanged_web_reward_only_once_and_limits_milestones(self):
        state = {"sDailyAbyssStatus": "claimed", "iTotalLottery": 5,
                 "recoveryList": [{"sTaskKey": "recovery2", "sStatus": "claimable"}],
                 "cumulativeList": [{"sLevelKey": "6", "sStatus": "claimable"}]}
        self.prepare("festival26", {"result": state}, requests.Timeout(), {"result": state})
        self.assertEqual(self.execute(), [call("646565"), call("646570", sTaskKey="recovery2"), call("646565")])
        self.assertTrue(self.summary["needs_recovery"])
        self.assertFalse(self.summary["receipts"])
        self.prepare("festival26", {"result": state}, {"iRet": 0, "sMsg": "已领取"})
        self.assertEqual(self.execute(), [call("646565"), call("646570", sTaskKey="recovery2")])
        self.assertFalse(self.summary["receipts"])

    def test_full_phone_with_enabled_plan_delegates_to_normal_run_only(self):
        self.prepare("phone", {"bindFlag": 0, "isMonthDo": "0", "iIntegral": 6, "isGetReward": 1})
        self.activity.directory = Mock()
        with patch("activity_auto_rewards.has_auto_reward", return_value=True):
            self.activity.run(self.summary, False)
        self.assertTrue(self.summary["needs_recovery"])
        self.assertFalse(self.summary["pending"])
        self.activity.call.assert_called_once_with("414203")

    def test_limit_stops_before_next_claim_or_recheck(self):
        before = {"bindFlag": "0", "isGetReward": 0, "isMonthDo": 0, "iIntegral": 1}
        self.prepare("phone", before, ActivityError("请求频繁", 429))
        self.assertEqual(self.execute(), [call("414203"), call("415395")])
        self.assertTrue(self.summary["rate_limited"])
        self.assertFalse(self.summary["receipts"])
        self.assertFalse(self.summary.get("needs_recovery"))

    def test_festival_expired_session_does_not_submit_subsequent_claims(self):
        self.prepare("festival26", {"result": {"sDailyAbyssStatus": "claimable",
                                               "cumulativeList": [{"sStatus": "claimable"}]}},
                     WebAuthError("授权过期"))
        self.assertEqual(self.execute(), [call("646565"), call("646567")])
        self.assertTrue(self.summary["web_auth_expired"])
        self.assertFalse(self.summary["receipts"])

    def test_dxl_only_claims_eligible_reading_and_existing_quiz_then_rechecks(self):
        state = {"claims": {"base": 1}, "read": {key: 1 for key in list(DXL_VOLUMES)[:3]}, "quiz": {"drawn": True}}
        updated = {**state, "claims": {"base": 1, "three": 1}}
        self.prepare("dxl26", state, {}, {}, {"result": updated})
        self.assertEqual(self.execute(), [call("657926"), call("657936", sRewardKey="three"),
                                          call("657936", sRewardKey="quiz"), call("657926")])
        self.assertEqual(self.summary["receipts"], ["修行奖励 · 参悟三卷"])
        self.assertTrue(self.summary["needs_recovery"])
        self.assertIn("尚未确认", str(self.summary["pending"]))
        self.prepare("dxl26", {**updated, "quiz": None})
        self.assertEqual(self.execute(), [call("657926")])
        self.assertFalse(self.summary["receipts"])
        self.assertTrue(self.summary["needs_recovery"])
        self.prepare("dxl26", {"read": {}, "claims": dict.fromkeys(("base", "three", "six", "quiz"), 1)})
        self.assertEqual(self.execute(), [call("657926")])
        self.assertFalse(self.summary.get("needs_recovery"))

    def test_dxl_malformed_status_never_claims(self):
        for state in ({"claims": {"six": "unknown"}, "read": {}}, {"read": {}}, {"claims": []}):
            self.prepare("dxl26", state)
            with self.assertRaises(ActivityError):
                self.execute()
            self.activity.call.assert_called_once_with("657926")

    def test_guide_uses_positive_gift_count_only_and_never_visits(self):
        for hold in ("0", -1, None, "unknown"):
            self.prepare("guide26", {"sHoldGift": hold, "sLook": 1})
            self.assertEqual(self.execute(), [call("553420")])
        self.prepare("guide26", {"sHoldGift": "1", "sLook": 1}, {"iRet": 0})
        self.assertEqual(self.execute(), [call("553420"), call("553424")])
        self.assertEqual(self.summary["receipts"], ["回流指引礼包"])
        self.prepare("guide26", {"sHoldGift": 1}, {"iRet": 0, "sMsg": "已领取"})
        self.execute()
        self.assertFalse(self.summary["receipts"])
