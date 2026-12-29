"""编年月累签只用离线应答及临时目录，绝不加载账户。"""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from activity_chronicle import MONTHLY_STATUS_FILE, run_chronicle_monthly
from activity_http import ActivityError, AssistantAuthError
from activity_tasks import activity_task_rows


QUERY = "/yoyo/getgradesignindays"
CLAIM = "/yoyo/dnf/signcumulativereward"
TEN = {"iDays": 10, "sAvatarName": "编年十日之约", "sAvatarIcon": "not logged"}
TWENTY_THREE = {"iDays": 23, "sAvatarName": "编年廿三同行", "sAvatarIcon": "not logged"}
FULL = {"iDays": 31, "sAvatarName": "编年全程相伴", "sAvatarIcon": "not logged"}


def success(data):
    return {"returnCode": 0, "result": 0, "data": data}


class MonthlyAvatarTests(TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("activity_chronicle.account_directory", return_value=directory))
        self.file = directory / MONTHLY_STATUS_FILE
        self.now = self.enterContext(patch("activity_chronicle.beijing_now", return_value=datetime(2026, 12, 28)))
        self.pc = SimpleNamespace(call=Mock(side_effect=self.respond), SESSION={"userId": "offline"})
        self.enterContext(patch.dict("sys.modules", {"peak_client": self.pc}))
        self.progress = success({"signInDays": 26, "signRewards": [
            dict(TEN, iDayType=1), dict(TWENTY_THREE, iDayType=1), dict(FULL, iDayType=2)],
            "signInLottery": {"canReceive": 1, "canReceiveTimes": 8}})
        self.reply = success([TEN, TWENTY_THREE])

    def respond(self, method, path):
        self.assertEqual(method, "POST")
        response = {QUERY: self.progress, CLAIM: self.reply}[path]
        if isinstance(response, Exception):
            raise response
        return response

    def execute(self, check_only=False, **flags):
        summary = {"actions": [], "pending": [], "receipts": [], **flags}
        run_chronicle_monthly(summary, check_only)
        self.assertNotIn("not logged", str(summary))
        return summary

    def test_check_and_under_threshold_are_read_only(self):
        check = self.execute(check_only=True)
        self.assertIn("达标 2 档", check["actions"][0]["result"])
        self.assertFalse(check["receipts"])
        self.progress["data"]["signInDays"] = "9"
        self.assertIn("未达标", self.execute()["actions"][0]["result"])
        self.assertEqual(self.pc.call.call_args_list, [call("POST", QUERY)] * 2)
        self.assertFalse(self.file.exists())

    def test_desktop_displays_days_and_award_separately(self):
        config = {"enabled": ["chronicle"], "lottery": False}
        plan = [row[0] for row in activity_task_rows(config, {}, {})]
        self.assertIn("编年月累签头像框", plan)
        self.assertIn("043 浏览资讯或动态", plan)
        result = {"activity_tasks": {"chronicle": self.execute()["actions"]}}
        rows = activity_task_rows(config, result, {})
        self.assertEqual(rows[1][:3], ("编年月累签头像框（已签 26 天）", "—", "新领 2 个"))
        self.assertEqual(activity_task_rows(dict(config, enabled=[]), result, {}), [])

    def test_receipts_deduplicated_per_account_month_and_eligible_avatar(self):
        self.reply = success([TEN, TWENTY_THREE, TEN])
        result = self.execute()
        self.assertEqual(result["receipts"], ["编年月累签头像框 · 编年十日之约", "编年月累签头像框 · 编年廿三同行"])
        self.assertFalse(result["pending"])
        self.now.return_value = datetime(2026, 12, 29)
        self.assertFalse(self.execute()["receipts"])
        self.assertEqual(self.pc.call.call_args_list, [call("POST", QUERY), call("POST", CLAIM), call("POST", QUERY)])
        self.pc.SESSION["userId"] = "second"
        self.assertEqual(self.execute()["receipts"], result["receipts"])
        self.now.return_value = datetime(2027, 1, 26)
        self.assertEqual(self.execute()["receipts"], result["receipts"])

    def test_full_month_uses_actual_length_and_does_not_count_earlier_prizes_twice(self):
        self.now.return_value = datetime(2028, 2, 29)
        self.progress["data"]["signInDays"] = 28
        self.assertEqual(len(self.execute()["receipts"]), 2)
        self.progress["data"]["signInDays"] = 29
        self.reply = success([TEN, TWENTY_THREE, dict(FULL, iDays=29)])
        self.assertEqual(self.execute()["receipts"], ["编年月累签头像框 · 编年全程相伴"])

    def test_empty_and_timeout_do_not_mark_received_or_retry_within_day(self):
        self.reply = success([])
        empty = self.execute()
        self.assertFalse(empty["receipts"])
        self.assertIn("无新增", empty["actions"][0]["result"])
        self.assertFalse(self.execute()["receipts"])
        self.now.return_value = datetime(2026, 12, 29)
        self.reply = TimeoutError("not logged")
        self.assertTrue(self.execute()["network_failure"])
        self.reply = success([TEN])
        self.assertFalse(self.execute()["receipts"])
        self.assertEqual(self.pc.call.call_args_list.count(call("POST", CLAIM)), 2)
        self.now.return_value = datetime(2026, 12, 30)
        self.assertEqual(self.execute()["receipts"], ["编年月累签头像框 · 编年十日之约"])

    def test_invalid_progress_or_day_change_never_submits(self):
        info = self.progress["data"]
        for reply in (None, "not logged", [], success(None), success({}), success(dict(info, signInDays=True)),
                      success(dict(info, signInDays=29)), success(dict(info, signRewards=[{}])),
                      success(dict(info, signRewards=[dict(TEN, iDayType=3)])),
                      success(dict(info, signRewards=[dict(TEN, sAvatarName="not logged\n", iDayType=1)]))):
            self.progress = reply
            self.assertTrue(self.execute()["pending"])
        self.progress = success(info)
        self.now.side_effect = [datetime(2026, 12, 28), datetime(2026, 12, 29)]
        self.assertTrue(self.execute()["pending"])
        self.assertNotIn(call("POST", CLAIM), self.pc.call.call_args_list)
        self.assertFalse(self.file.exists())

    def test_no_receipt_for_failures_or_ambiguous_awards(self):
        for reply in (None, [], {}, success(None), success({}), success([{}]), success([TEN, None]), success([FULL]),
                      success([dict(TEN, msg="已领取")]), dict(success([TEN]), returnMsg="重复领取"),
                      {"returnCode": 0, "data": [TEN]}, {"result": 0, "data": [TEN]},
                      dict(success([TEN]), result=200), dict(success([TEN]), returnCode=False),
                      dict(success([TEN]), result=1, returnMsg="not logged")):
            with self.subTest(reply=reply):
                self.file.unlink(missing_ok=True)
                self.reply = reply
                result = self.execute()
                self.assertFalse(result["receipts"])
                self.assertTrue(result["pending"])

    def test_expired_login_and_rate_limits(self):
        self.execute(auth_expired=True)
        self.execute(rate_limited=True)
        self.pc.call.assert_not_called()
        self.reply = AssistantAuthError("助手登录失效")
        self.assertTrue(self.execute()["auth_expired"])
        self.reply = success([TEN])
        self.assertEqual(len(self.execute()["receipts"]), 1)
        self.progress = ActivityError("not logged", 429)
        self.assertTrue(self.execute()["rate_limited"])

    def test_unreadable_cache_stops_before_submitting(self):
        for content in ("[]", "{", "null", '{"received": 7}', '{"received": [[]], "month":"2026-12","user_id":"offline"}'):
            self.file.write_text(content, encoding="utf-8")
            self.assertTrue(self.execute()["pending"])
        self.assertNotIn(call("POST", CLAIM), self.pc.call.call_args_list)
