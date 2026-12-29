"""只用模拟回执确认本次实际领取的任务和礼包，禁止联网或读取真实登录文件。"""
import importlib
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

from activity_chronicle import record_chronicle_receipt, run_chronicle_extras, run_chronicle_recovery
from activity_http import ActivityError
from desktop_storage import write_json


TODAY = "2026-12-28"
NOW = datetime.fromisoformat(TODAY)


class ChronicleReceiptTests(TestCase):
    def setUp(self):
        self.pc = Mock()
        self.enterContext(patch.dict(sys.modules, {"peak_client": self.pc, "native_client": Mock()}))
        sys.modules.pop("daily", None)
        self.daily = importlib.import_module("daily")
        self.enterContext(patch("daily.beijing_now", return_value=NOW))
        self.enterContext(patch("activity_chronicle.beijing_now", return_value=NOW))
        self.pc.task_list_app.return_value = []
        self.pc.claim_sign.return_value = {"code": 200}
        self.pc.claim_basic_all.return_value = {"code": 200, "sendNum": "2"}
        self.pc.claim_task.return_value = {"returnCode": 0, "result": 0, "data": 30}
        self.tasks = [
            {"mActionId": "001", "mStatus": 2, "name": "签到", "pActionId": "101", "pStatus": 2},
            {"mActionId": "005", "mStatus": 1, "name": "旧奖励", "pActionId": "105", "pStatus": 1}]
        self.sign = {"signStatus": 1, "giftStatus": 0}
        self.gift = {"sLbCode": "box", "isLock": 0, "isUsed": 0, "iLbSel1": "1", "giftName": "礼盒"}
        self.top = {"level": 5, "totalExp": 30, "point": "0"}
        self.summary = {"actions": [], "pending": [], "receipts": ["其他奖励"]}
        self.pc.call.side_effect = self.reply

    def reply(self, method, path, extra=None):
        return {
            "/yoyo/getgradesignindays": {"returnCode": 0, "result": 0, "data": {
                "signInDays": 1, "signRewards": [{"iDays": 10, "iDayType": 1, "sAvatarName": "编年十日之约"}]}},
            "/yoyo/dnf/getmonthsigngifts": {"data": {TODAY: self.sign}},
            "/yoyo/dnf/getuseractivitytopinfo": {"data": self.top},
            "/yoyo/dnf/getusertasklist": {"data": {"hasPartner": 1, "pUserId": 2, "taskList": self.tasks}},
            "/yoyo/dnf/doactionincrexp": {"returnCode": 0, "data": 35},
            "/peak/list/sign": {"gifts": [{"date": TODAY, "status": 0}, {"date": "旧", "status": 1}]},
            "/peak/list/basic": {"hasPartner": 1, "basic1List": [self.gift],
                                 "basic2List": [self.gift, self.gift, {**self.gift, "isUsed": 1}]},
            "/peak/send/basic": {"code": 200},
        }[path]

    def test_daily_gifts_and_task_receipts_only_once(self):
        result = self.daily.run()
        self.assertEqual(result["receipts"], [f"签到礼包 {TODAY}", "编年史任务 签到", "编年史等级礼包 × 2"])
        self.assertEqual(result["assets"], {"fragments": 0})
        self.assertEqual(result["exp_total"], 30)
        self.pc.claim_task.assert_called_once_with("001")
        self.assertFalse(result["pending"])

    def test_daily_check_only_updates_balance(self):
        self.top["point"] = 12
        result = self.daily.run(check_only=True)
        self.assertEqual(result["assets"], {"fragments": 12})
        self.assertFalse(result.get("receipts"))
        self.pc.claim_task.assert_not_called()
        self.pc.claim_basic_all.assert_not_called()
        self.pc.claim_sign.assert_not_called()

    def test_late_sign_confirmation_records_one_receipt_and_unknown_status_does_not_send(self):
        self.tasks = []
        self.pc.claim_basic_all.return_value = {"code": 200, "sendNum": 0}
        self.sign = {"signStatus": "1"}
        self.assertFalse(self.daily.run().get("receipts"))
        self.pc.claim_sign.assert_not_called()
        self.pc.call.side_effect = [
            {"data": {TODAY: {"signStatus": None}}},
            {"data": {"taskList": []}},
            {"data": {TODAY: {"signStatus": "1", "giftStatus": "0"}}},
            {"data": self.top},
        ]
        result = self.daily.run()
        self.assertEqual(result["receipts"], [f"签到礼包 {TODAY}"])
        self.assertFalse(result["pending"])
        self.pc.claim_sign.assert_called_once()

    def test_old_and_empty_claims_and_missing_balance_are_excluded(self):
        self.top.pop("point")
        self.sign["giftStatus"] = 1
        self.pc.claim_task.return_value = {"returnCode": 0, "data": 0}
        for basic in ({"code": 200, "sendNum": 0}, {"code": 200}, {"code": 200, "sendNum": "1", "msg": "已领取"}):
            self.pc.claim_basic_all.return_value = basic
            result = self.daily.run()
            self.assertFalse(result.get("receipts"))
            self.assertNotIn("fragments", result.get("assets", {}))
        self.pc.claim_sign.assert_not_called()
        self.pc.claim_basic_all.side_effect = ActivityError("无礼包", 200031)
        self.assertFalse(self.daily.run().get("receipts"))

    def test_extras_and_recovery_only_count_confirmed_claims(self):
        run_chronicle_extras(self.summary, True)
        self.assertEqual(self.summary["receipts"], ["其他奖励"])
        run_chronicle_extras(self.summary, False)
        self.assertEqual(self.summary["receipts"],
                         ["其他奖励", "搭档任务 签到", f"连续签到奖励 {TODAY}", "搭档礼包 礼盒"])
        self.summary["receipts"] = []
        run_chronicle_recovery(self.summary)
        self.assertEqual(self.summary["receipts"], ["编年史任务 签到", "搭档任务 签到", f"签到礼包 {TODAY}",
                                                   "等级礼包 礼盒", "搭档礼包 礼盒"])
        self.assertFalse(self.summary["pending"])
        self.assertEqual(sum(row["action"] == "编年月累签头像框" for row in self.summary["actions"]), 2)

    def test_structurally_invalid_unearned_and_failed_messages_never_count(self):
        for reply in (None, "今日已领取", {}, {"code": 500}, {"code": 200, "msg": "重复领取"},
                      {"code": 200, "result": 1}, {"result": 0, "data": False},
                      {"result": 0, "data": -1}, {"result": 0, "data": 9, "returnMsg": "尚未完成"}):
            record_chronicle_receipt(self.summary, "礼包", reply)
            record_chronicle_receipt(self.summary, "经验", reply, task=True)
        self.assertEqual(self.summary["receipts"], ["其他奖励"])


class LocalRoleFlagTests(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        sample = {"uin": "12345", "userId": "111", "token": "offline", "sRoleId": "123", "roleConfirmed": True}
        write_json(folder / "session.json", sample)
        self.enterContext(patch.dict(sys.modules))
        sys.modules.pop("peak_client", None)
        self.enterContext(patch("desktop_storage.account_directory", return_value=folder))
        transport = self.enterContext(patch("urllib.request.urlopen"))
        transport.return_value.__enter__.return_value.read.return_value = b'{"code":200}'
        pc = importlib.import_module("peak_client")
        self.enterContext(patch.object(pc, "sign", return_value="offline"))
        self.pc, self.transport, self.sample = pc, transport, sample

    def test_local_confirmation_is_not_sent_or_removed_from_account(self):
        pc, transport, sample = self.pc, self.transport, self.sample
        for session in (None, sample):
            pc.call("POST", "/yoyo/dnf/getusertasklist", session=session)
            fields = parse_qs(transport.call_args.args[0].data.decode())
            self.assertNotIn("roleConfirmed", fields)
            self.assertNotIn("roleConfirmed", pc.sign.call_args.args[2])
            self.assertEqual(fields["sRoleId"], ["123"])
        self.assertTrue(sample["roleConfirmed"])
        self.assertTrue(pc.SESSION["roleConfirmed"])

    def test_ambiguous_role_cannot_receive_or_exchange_but_queries_still_work(self):
        self.pc.SESSION.update(roleConfirmed=False)
        for session in (None, {**self.sample, "roleConfirmed": False}):
            for path in ("/peak/send/basic", "/peak/send/sign", "/peak/batchSend/basic",
                         "/peak/send/lottery", "/peak/send/exchange"):
                with self.assertRaisesRegex(ActivityError, "角色管理"):
                    self.pc.call("GET", path, session=session)
        self.transport.assert_not_called()
        self.pc.sign.assert_not_called()
        self.pc.call("GET", "/peak/list/basic")
        self.pc.call("POST", "/yoyo/dnf/getusertasklist")
        self.assertEqual(self.transport.call_count, 2)
        self.pc.call("GET", "/peak/send/sign", session=self.sample)
        self.assertEqual(self.transport.call_count, 3)
