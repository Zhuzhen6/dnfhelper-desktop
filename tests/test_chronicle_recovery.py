"""只用模拟状态验证编年史延后复查。"""
from datetime import datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from activity_chronicle import run_chronicle_recovery
from activity_http import ActivityError, AssistantAuthError


class ChronicleRecoveryTests(TestCase):
    def setUp(self):
        self.enterContext(patch("activity_chronicle.beijing_now", return_value=datetime(2026, 12, 28)))
        self.summary = {"actions": [], "pending": [], "assets": {"daoju": 3}}
        self.tasks = {"hasPartner": True, "pUserId": "123456", "taskList": [
            {"name": "已达标", "mActionId": "005", "mStatus": "2", "pActionId": "105", "pStatus": 2},
            {"mActionId": "001", "mStatus": 0}, {"mActionId": "008", "mStatus": 0},
            {"mActionId": "009", "mStatus": 1}, {"mActionId": "045"}, {"mActionId": "047", "mStatus": 2},
        ]}
        gift = {"isLock": 0, "isUsed": "0", "sLbCode": "basic_1", "iLbSel1": "1"}
        self.basic = {"hasPartner": True, "basic1List": [
            gift, gift, {**gift, "sLbCode": "locked", "isLock": 1},
            {**gift, "sLbCode": "used", "isUsed": "1"}, {**gift, "sLbCode": "choice", "SubGifts": ["a", "b"]}],
            "basic2List": [{**gift, "sLbCode": "basic_2"}]}
        sign = {"signStatus": 1, "giftStatus": 0}
        self.signs = {"2026-11-28": sign, "2026-12-25": {**sign, "giftStatus": 1},
                      "2026-12-26": {**sign, "signStatus": 0}, "2026-12-27": {},
                      "2026-12-28": sign, "2026-12-29": sign}
        self.top = [{"level": 2, "point": 0, "totalExp": 20}, {"level": "3", "point": "5", "totalExp": 35}]
        self.sent = []
        self.pc = SimpleNamespace(call=Mock(side_effect=self.respond), claim_task=Mock(return_value={"code": 200}),
                                  claim_sign=Mock(return_value={"code": 200}))
        self.daily = SimpleNamespace(
            task_snapshot_app=Mock(return_value=self.tasks["taskList"] + [
                {"mActionId": "049", "mStatus": 2, "pActionId": "149", "pStatus": 2}]),
            merged_tasks=Mock(return_value=[{"name": "最新", "mActionId": "005", "mStatus": 1}]))
        self.enterContext(patch.dict("sys.modules", {"daily": self.daily, "peak_client": self.pc}))

    def respond(self, method, path, extra=None):
        if path == "/yoyo/dnf/getuseractivitytopinfo":
            return {"data": self.top.pop(0)}
        if path == "/yoyo/dnf/getusertasklist":
            return {"data": self.tasks}
        if path == "/yoyo/dnf/getmonthsigngifts":
            return {"data": self.signs}
        if path == "/peak/list/basic":
            return self.basic
        if path == "/yoyo/dnf/doactionincrexp":
            self.sent.append(extra["actionId"])
        elif path == "/peak/send/basic":
            self.sent.append((extra["mold"], extra["amsid"]))
        else:
            self.fail(f"复查使用了非预期接口 {path}")
        return {"code": 200}

    def test_only_ready_tasks_free_gifts_and_signed_days_with_live_status(self):
        run_chronicle_recovery(self.summary)
        self.assertEqual(self.pc.claim_task.call_args_list, [call("005"), call("049"), call("149")])
        self.pc.claim_sign.assert_called_once_with("2026-12-28")
        self.assertEqual(self.sent, ["105", ("1", "basic_1"), ("2", "basic_2")])
        self.assertFalse(self.summary["pending"])
        self.assertEqual(self.summary["tasks"][0]["my_status"], "已领取")
        self.assertEqual(self.summary["tasks_updated_at"], "2026-12-28 00:00:00")
        self.assertEqual(self.summary["assets"], {"daoju": 3, "fragments": 5})
        self.assertEqual(self.summary["exp_total"], 35)
        self.assertEqual(self.summary["level"], 3)

    def test_no_existing_partner_skips_all_partner_steps(self):
        self.tasks.update(hasPartner="0", pUserId="")
        run_chronicle_recovery(self.summary)
        self.assertEqual(self.pc.claim_task.call_args_list, [call("005"), call("049")])
        self.assertEqual(self.sent, [("1", "basic_1")])

    def test_malformed_rows_and_uncertain_partner_never_cause_claims(self):
        self.tasks.update(hasPartner="1", pUserId="",
                          taskList=[{"mActionId": [], "mStatus": 2, "pActionId": "105", "pStatus": 2}])
        self.basic.update(basic1List=[{"isUsed": 0, "isLock": 0, "sLbCode": ["?"], "iLbSel1": 0}])
        self.daily.task_snapshot_app.return_value = "unknown"
        self.daily.merged_tasks.return_value = [None]
        self.signs = {"2026-12-01?": {"signStatus": 1, "giftStatus": 0}}
        run_chronicle_recovery(self.summary)
        self.pc.claim_task.assert_not_called()
        self.pc.claim_sign.assert_not_called()
        self.assertEqual(self.sent, [])
        self.assertTrue(self.summary["pending"])
        self.assertNotIn("tasks", self.summary)
        self.assertEqual(self.summary["assets"]["fragments"], 5)

    def test_basic_needs_partner_and_explicit_unlock_and_unused(self):
        self.basic.update(hasPartner="false", basic1List=[{"isUsed": "0"}, {"isLock": "0"}])
        run_chronicle_recovery(self.summary)
        self.assertEqual(self.sent, ["105"])

    def test_stops_on_rate_limit_or_expired_login(self):
        for error in (ActivityError("限流", 429), AssistantAuthError("过期")):
            self.top = [{"level": 4, "point": 0}]
            self.pc.claim_task.reset_mock()
            self.pc.claim_task.side_effect = error
            run_chronicle_recovery(self.summary)
            self.pc.claim_task.assert_called_once()
            self.pc.claim_sign.assert_not_called()
            self.assertEqual(self.sent, [])
            self.assertEqual(self.summary["assets"]["fragments"], 0)
        self.assertTrue(self.summary["auth_expired"])

    def test_closed_event_never_attempts_to_collect(self):
        self.top = [{"isClose": True}]
        with self.assertRaisesRegex(ActivityError, "未开放"):
            run_chronicle_recovery(self.summary)
        self.pc.call.assert_called_once()
        self.assertEqual(self.sent, [])
