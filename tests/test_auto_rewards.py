"""各账户使用临时目录，所有余额、绑定和兑换请求使用离线数据。"""
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from activity_auto_rewards import (
    _locked, has_auto_reward, load_plans, make_plan, run_auto_rewards, save_plan, slot_for,
)
from activity_http import ActivityError
from activity_rewards import Choice


class AutoRewardsTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.session = {"uin": "o012345", "sRoleId": "1234", "sPartition": "43", "uniqueRoleId": "8881"}
        self.http = Mock()
        self.now = self.enterContext(patch("activity_auto_rewards.beijing_now", return_value=datetime(2026, 12, 28)))
        self.beans = Choice("礼盒", "7:10:namehash", 10, "聚豆")
        self.phone = Choice("装备提升礼盒", "2", 2, "积分")
        self.role = ("43", "1234")
        self.draw = Choice("碎片抽奖", "draw", 10, "碎片", 5)

    def save(self, key, item, reserve=0, limit=1, role=None, reviewed=False):
        plan = make_plan(key, item, self.session, role, reserve, limit)
        save_plan(self.path, slot_for(key, item), plan, reviewed=reviewed)

    def execute(self, key="daoju", **extra):
        summary = {"actions": [], "pending": [], **extra}
        run_auto_rewards(self.path, key, self.http, self.session, {}, summary)
        return summary

    def test_default_disabled_and_other_accounts_never_query(self):
        with patch("activity_rewards.query_choices") as query:
            for key in ("chronicle", "phone", "xinyue", "daoju", "other"):
                self.assertFalse(self.execute(key)["actions"])
            self.assertEqual(list(self.path.iterdir()), [])
            self.save("daoju", self.beans)
            self.assertTrue(has_auto_reward(self.path, "daoju"))
            self.assertFalse(has_auto_reward(self.path, "phone"))
            self.assertFalse(self.execute("xinyue")["actions"])
            self.assertFalse(self.execute(web_auth_expired=True)["actions"])
            self.assertFalse(self.execute(auth_expired=True)["actions"])
            first = self.path
            self.path = Path(self.enterContext(TemporaryDirectory()))
            self.assertFalse(self.execute()["actions"])
            save_plan(first, "daoju", None)
            self.path = first
            self.assertFalse(self.execute()["actions"])
            query.assert_not_called()

    def test_cannot_authorize_reference_price_or_invalid_limits(self):
        for reserve, limit in ((-1, 1), (True, 1), (0, 0), (1, 32), (0, "1")):
            with self.assertRaises(ActivityError):
                self.save("daoju", self.beans, reserve, limit)
        for reserve, limit in ((5, 1), (0, 2)):
            with self.assertRaises(ActivityError):
                self.save("phone", self.phone, reserve, limit, self.role)
        with self.assertRaises(ActivityError):
            self.save("xinyue", Choice("参考 · 礼盒", "coins:123", 1, "勇士币", 0), role="43:1234")
        self.session["roleConfirmed"] = False
        with self.assertRaises(ActivityError):
            self.save("chronicle", self.draw)
        self.assertFalse(load_plans(self.path))

    def test_account_and_role_mismatch_never_query(self):
        self.save("daoju", self.beans)
        with patch("activity_rewards.query_choices") as query:
            for field in ("uin", "sRoleId", "sPartition", "uniqueRoleId"):
                with patch.dict(self.session, {field: "42"}):
                    self.assertTrue(self.execute()["pending"])
            query.assert_not_called()

    def test_assistant_plans_pin_unique_id_and_old_incomplete_plans_require_confirmation(self):
        with patch("activity_rewards.query_choices") as query:
            for key, item in (("daoju", self.beans), ("chronicle", self.draw)):
                with patch.dict(self.session, uniqueRoleId=""):
                    with self.assertRaisesRegex(ActivityError, "角色编号"):
                        self.save(key, item)
                self.save(key, item)
                with patch.dict(self.session, uniqueRoleId="9999"):
                    self.assertIn("角色已变化", str(self.execute(key)["pending"]))
                slot = slot_for(key, item)
                old = {**load_plans(self.path)[slot], "role": "43:1234"}
                save_plan(self.path, slot, old)
                self.assertIn("角色已变化", str(self.execute(key)["pending"]))
            query.assert_not_called()

    def mock_beans(self):
        self.balance = self.enterContext(patch("activity_rewards.daoju_balance", return_value=60))
        self.goods = self.enterContext(patch("activity_rewards.daoju_choices",
                                             return_value={self.beans.key: "礼盒 · 10 聚豆"}))
        self.submit = self.enterContext(patch("activity_rewards.exchange_daoju"))

        def order(*args, before_submit, reserve):
            before_submit()
            self.assertTrue(load_plans(self.path)["daoju"]["pending"])
            self.balance.return_value -= 10
            return "礼盒"
        self.submit.side_effect = order

    def test_price_name_identity_and_reserve_are_checked(self):
        self.mock_beans()
        self.save("daoju", self.beans, reserve=51)
        self.execute()
        self.balance.return_value = 100
        for change in ({"7:11:namehash": "礼盒 · 11 聚豆"}, {self.beans.key: "其他 · 10 聚豆"}, {}):
            self.goods.return_value = change
            self.assertIn("不可用", str(self.execute()["pending"]))
        self.submit.assert_not_called()
        self.assertEqual(load_plans(self.path)["daoju"]["used"], 0)

    def test_limit_survives_repeated_runs_reconfiguration_and_month_rollover(self):
        self.mock_beans()
        self.save("daoju", self.beans, reserve=5, limit=2)
        self.assertEqual(self.execute()["assets"], {"daoju": 50})
        self.execute()
        save_plan(self.path, "daoju", None)
        self.save("daoju", self.beans, reserve=5, limit=2)
        self.execute()
        self.submit.assert_called_once()
        self.assertEqual(self.submit.call_args.kwargs["reserve"], 5)
        self.now.return_value = datetime(2026, 12, 29)
        self.assertEqual(self.execute()["assets"]["daoju"], 40)
        self.now.return_value = datetime(2026, 12, 30)
        self.execute()
        self.assertEqual(self.submit.call_count, 2)
        self.now.return_value = datetime(2027, 1, 1)
        self.assertEqual(self.execute()["assets"]["daoju"], 30)
        self.assertEqual(load_plans(self.path)["daoju"]["used"], 1)

    def test_uncertain_writes_never_repeat_without_review(self):
        self.mock_beans()
        self.save("daoju", self.beans, limit=2)

        def timeout(*args, before_submit, reserve):
            before_submit()
            raise TimeoutError()
        self.submit.side_effect = timeout
        uncertain = self.execute()
        self.assertIn("暂停", str(uncertain["pending"]))
        self.assertNotIn("daoju", uncertain["assets"])
        self.assertNotIn("receipts", uncertain)
        self.now.return_value = datetime(2027, 1, 1)
        self.assertIn("结果不明", str(self.execute()["pending"]))
        save_plan(self.path, "daoju", None)
        with self.assertRaises(ActivityError):
            self.save("daoju", self.beans, limit=2)
        self.save("daoju", self.beans, limit=2, reviewed=True)
        self.assertFalse(load_plans(self.path)["daoju"]["pending"])
        self.submit.assert_called_once()

    def test_result_can_be_reviewed_and_disabled_even_if_goods_disappear(self):
        self.mock_beans()
        self.save("daoju", self.beans)
        def timeout(*args, before_submit, reserve):
            before_submit()
            raise TimeoutError()
        self.submit.side_effect = timeout
        self.execute()
        save_plan(self.path, "daoju", None, reviewed=True)
        plan = load_plans(self.path)["daoju"]
        self.assertFalse(plan["enabled"])
        self.assertFalse(plan["pending"])
        self.assertEqual(plan["used"], 1)

    def test_interrupted_process_and_concurrent_worker_cannot_duplicate(self):
        self.mock_beans()
        self.save("daoju", self.beans)
        with _locked(self.path):
            self.assertIn("正在执行", str(self.execute()["pending"]))
        self.submit.assert_not_called()

        def crash(*args, before_submit, reserve):
            before_submit()
            raise KeyboardInterrupt()
        self.submit.side_effect = crash
        with self.assertRaises(KeyboardInterrupt):
            self.execute()
        self.assertIn("结果不明", str(self.execute()["pending"]))
        self.submit.assert_called_once()

    def test_failed_journal_prevents_submission(self):
        self.mock_beans()
        self.save("daoju", self.beans)
        with patch("activity_auto_rewards.write_json", side_effect=OSError):
            self.assertIn("未提交", str(self.execute()["pending"]))
        self.assertEqual(self.balance.return_value, 60)
        self.assertEqual(load_plans(self.path)["daoju"]["used"], 0)

    def test_midnight_between_reads_and_submission_spends_nothing(self):
        self.mock_beans()
        self.save("daoju", self.beans)
        self.now.side_effect = [datetime(2026, 12, 31, 23, 59, 59), datetime(2027, 1, 1)]
        self.assertIn("日期已变化", str(self.execute()["pending"]))
        self.assertEqual(self.balance.return_value, 60)
        self.assertEqual(load_plans(self.path)["daoju"]["used"], 0)

    def test_midnight_during_draws_keeps_reserved_batch_paused(self):
        self.save("chronicle", self.draw, limit=3)
        api = Mock()
        self.enterContext(patch.dict(sys.modules, {"peak_client": Mock(call=api)}))
        self.enterContext(patch("activity_chronicle_rewards.sleep"))
        top, goods = {"data": {"level": 1, "point": 35}}, {"gifts": []}
        api.side_effect = [top, goods, top, goods, {"gifts": [{"sLbCode": "lottery_0007", "iCard": 10}]},
                           {"giftName": "A", "money": 35, "value": 25}]
        now = datetime(2026, 12, 31, 23, 59, 59)
        self.now.side_effect = [now, now, datetime(2027, 1, 1)]
        result = self.execute("chronicle")
        self.assertIn("日期已变化", str(result["pending"]))
        self.assertEqual(api.call_count, 6)
        plan = load_plans(self.path)["chronicle_draw"]
        self.assertEqual(plan["used"], 3)
        self.assertTrue(plan["pending"])

    def test_phone_only_full_and_unclaimed_then_records_final_balance(self):
        self.save("phone", self.phone, reserve=4, role=self.role)
        api = self.enterContext(patch("activity_rewards.IdeActivity")).return_value
        api.query_binding.return_value = self.role
        self.enterContext(patch("activity_rewards.phone_goods", return_value=[self.phone]))
        initial = dict(bindFlag=0, iIntegral=6, isMonthDo=0)
        for changed in ({"iIntegral": 5}, {"isMonthDo": 1}, {"isMonthDo": None}):
            api.call.side_effect = [initial, {**initial, **changed}]
            self.execute("phone")
            self.assertEqual(load_plans(self.path)["phone"]["used"], 0)
        self.assertTrue(all(c.args[0] == "414203" for c in api.call.call_args_list))
        api.call.reset_mock()
        api.call.side_effect = [initial, initial, {}, {**initial, "iIntegral": 4}, {},
                                {**initial, "iIntegral": 5, "isMonthDo": 1}]
        self.assertEqual(self.execute("phone")["assets"]["phone_points"], 5)
        self.execute("phone")
        self.assertEqual([c.args[0] for c in api.call.call_args_list],
                         ["414203", "414203", "415424", "414203", "415262", "414203"])

    def test_month_end_draws_only_remaining_fragments_after_exchange(self):
        self.save("chronicle", self.draw, reserve=5, limit=10)
        api = Mock()
        self.enterContext(patch.dict(sys.modules, {"peak_client": Mock(call=api)}))
        self.enterContext(patch("activity_chronicle_rewards.sleep"))
        self.execute("chronicle")
        api.assert_not_called()
        self.now.return_value = datetime(2028, 2, 29)
        self.save("chronicle", Choice("礼盒", "ex_1", 30, "碎片"), reserve=10)
        top = {"data": {"level": 1, "point": 65}}
        after = {"data": {"level": 1, "point": 35}}
        item = {"sName": "礼盒", "sLbcode": "ex_1", "iCard": 30, "iNum": 1, "iLevel": 1,
                "isLock": 0, "usedNum": 0}
        goods = {"gifts": [item]}
        sold = {"gifts": [{**item, "usedNum": 1}]}
        pool = {"gifts": [{"sLbCode": "lottery_0007", "iCard": 10}]}
        api.side_effect = [top, goods, top, goods, {"code": 200}, after, sold, after, sold, after, sold, pool,
                           {"giftName": "A", "money": 35, "value": 25}, {"giftName": "B", "money": 25, "value": 15}]
        result = self.execute("chronicle")
        self.assertFalse(result["pending"])
        self.assertEqual(result["assets"]["fragments"], 15)
        self.assertEqual(result["receipts"], ["自动 · 礼盒 × 1", "自动 · 碎片抽奖 × 2"])
        self.assertEqual(load_plans(self.path)["chronicle_draw"]["used"], 2)
        self.assertEqual([c.args[1] for c in api.call_args_list if "/send/" in c.args[1]],
                         ["/peak/send/exchange", "/peak/send/lottery", "/peak/send/lottery"])
        self.execute("chronicle")
        self.assertEqual(api.call_count, 14)

    def test_xinyue_role_and_currency_plans_are_independent(self):
        items = [Choice("花束", "coins:1", 4, "勇士币"), Choice("礼盒", "points:1", 10, "成就点"),
                 Choice("荣耀镖局抽奖", "draw", 1, "张抽奖券", 6)]
        for item in items:
            self.save("xinyue", item, reserve=2, limit=5, role="43:1234")

        def catalog(*args, assets):
            assets.update(xinyue_coins=6, xinyue_points=12, xinyue_tickets=6)
            return "", items, role

        def execute(*args, before_submit, reserve, assets):
            before_submit()
            return "完成"
        role = "43:9999"
        self.enterContext(patch("activity_rewards.query_xinyue_choices", side_effect=catalog))
        submit = self.enterContext(patch("activity_rewards.redeem_xinyue", side_effect=execute))
        self.assertIn("角色", str(self.execute("xinyue")["pending"]))
        submit.assert_not_called()
        role = "43:1234"
        self.assertFalse(self.execute("xinyue")["pending"])
        self.assertEqual([(c.args[3].key, c.args[4], c.kwargs["reserve"]) for c in submit.call_args_list],
                         [("coins:1", 1, 2), ("points:1", 1, 2), ("draw", 4, 2)])
