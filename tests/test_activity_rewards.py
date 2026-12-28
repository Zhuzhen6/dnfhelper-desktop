"""兑换按次确认，不使用真实账户或实际余额。"""
from unittest import TestCase
from unittest.mock import Mock, patch

from activity_http import ActivityError
from activity_rewards import Choice, phone_goods, query_choices, redeem


class RewardTests(TestCase):
    def setUp(self):
        self.http = Mock()
        self.session = {"uin": "123456"}
        self.role = ("43", "456")
        self.choice = Choice("装备提升礼盒", "2", 2, "积分")
        self.activity = self.enterContext(patch("activity_rewards.IdeActivity")).return_value
        self.activity.query_binding.return_value = self.role
        self.http.request.return_value = Mock(
            is_redirect=False,
            content=('var exchangePackMap = {"2":{"name":"旧商品","req":4}};\n'
                     'var exchangePackMap2 = {"2":{"name":"装备提升礼盒","req":2},};').encode("gbk"))

    def phone(self, count=1):
        return redeem("phone", self.http, self.session, {}, self.choice, count, self.role)

    def test_phone_load_and_exchange_once(self):
        initial = {"bindFlag": "0", "iIntegral": 6}
        self.activity.call.side_effect = [initial, initial, {}, {**initial, "iIntegral": 4}]
        info, choices, role = query_choices("phone", self.http, self.session, {})
        self.assertEqual(choices, [self.choice])
        self.assertIn("6 分", info)
        self.assertEqual(role, self.role)
        self.activity.call.assert_called_once_with("414203")
        self.assertIn("剩余 4", self.phone())
        self.assertEqual([call.args[0] for call in self.activity.call.call_args_list],
                         ["414203", "414203", "415424", "414203"])
        self.activity.call.assert_any_call("415424", iIndex="2")

    def test_changed_goods_or_binding_prevents_submission(self):
        self.activity.call.return_value = {"bindFlag": "0", "iIntegral": 6}
        self.activity.query_binding.return_value = ("43", "999")
        with self.assertRaises(ActivityError):
            self.phone()
        self.activity.query_binding.return_value = self.role
        self.http.request.return_value.content = b'var exchangePackMap2 = {"2":{"name":"other","req":2}};'
        with self.assertRaises(ActivityError):
            self.phone()
        self.http.request.return_value.content = b'var exchangePackMap2 = unexpected();'
        with self.assertRaises(ActivityError):
            phone_goods(self.http)
        self.assertTrue(all(c.args == ("414203",) for c in self.activity.call.call_args_list))

    def test_phone_full_balance_claims_monthly_once_after_verified_exchange(self):
        before = {"bindFlag": "0", "iIntegral": "6", "isMonthDo": 0}
        after = {**before, "iIntegral": 4, "isMonthDo": "0"}
        verified = {**after, "iIntegral": 5, "isMonthDo": "1"}
        for response in ({}, TimeoutError()):
            with self.subTest(response=response):
                self.activity.call.reset_mock()
                self.activity.call.side_effect = [before, {}, after, response, verified]
                message = self.phone()
                self.assertIn("已补领", message)
                self.assertIn("剩余 5", message)
                self.assertEqual([c.args[0] for c in self.activity.call.call_args_list],
                                 ["414203", "415424", "414203", "415262", "414203"])

    def test_phone_no_claim_if_already_received_or_unknown(self):
        initial = {"bindFlag": 0, "iIntegral": 6, "isMonthDo": 0}
        for flag in (1, "1", None, False, "", "unknown"):
            with self.subTest(flag=flag):
                self.activity.call.reset_mock()
                self.activity.call.side_effect = [initial, {}, {**initial, "iIntegral": 4, "isMonthDo": flag}]
                self.assertIn("剩余 4", self.phone())
                self.assertEqual([c.args[0] for c in self.activity.call.call_args_list],
                                 ["414203", "415424", "414203"])

    def test_phone_unverified_exchange_never_claims_monthly(self):
        initial = {"bindFlag": 0, "iIntegral": 6, "isMonthDo": 0}
        for receipt in (initial, TimeoutError(), {}):
            with self.subTest(receipt=receipt):
                self.activity.call.reset_mock()
                self.activity.call.side_effect = [initial, {}, receipt]
                with self.assertRaisesRegex(ActivityError, "扣减未确认"):
                    self.phone()
                self.assertEqual([c.args[0] for c in self.activity.call.call_args_list], ["414203", "415424", "414203"])

    def test_phone_monthly_failure_reports_completed_exchange_without_retry(self):
        initial = {"bindFlag": 0, "iIntegral": 6, "isMonthDo": 0}
        after = {**initial, "iIntegral": 4}
        for claim, result in ((ActivityError("失败"), after), ({}, TimeoutError()),
                              ({}, {**after, "isMonthDo": 1}), ({}, {**after, "iIntegral": 5})):
            with self.subTest(claim=claim, result=result):
                self.activity.call.reset_mock()
                self.activity.call.side_effect = [initial, {}, after, claim, result]
                with self.assertRaisesRegex(ActivityError, "已兑换.*勿重复兑换.*补领未确认"):
                    self.phone()
                self.assertEqual([c.args[0] for c in self.activity.call.call_args_list],
                                 ["414203", "415424", "414203", "415262", "414203"])

    def test_insufficient_balance_and_uncertain_receipt(self):
        self.activity.call.return_value = {"bindFlag": "0", "iIntegral": 1}
        with self.assertRaisesRegex(ActivityError, "积分"):
            self.phone()
        self.activity.call.assert_called_once_with("414203")
        self.activity.call.return_value = {"bindFlag": "0", "iIntegral": 6}
        with self.assertRaisesRegex(ActivityError, "未确认"):
            self.phone()
        self.assertEqual(sum(c.args[0] == "415424" for c in self.activity.call.call_args_list), 1)

    def test_invalid_count_does_not_contact_server(self):
        for count in (0, -1, 2, True, "1"):
            with self.assertRaises(ActivityError):
                self.phone(count)
        self.activity.call.assert_not_called()

    def test_unaffordable_good_visible_but_disabled(self):
        self.activity.call.return_value = {"bindFlag": 0, "iIntegral": 1}
        _, choices, role = query_choices("phone", self.http, self.session, {})
        self.assertEqual(choices[0].maximum, 0)
        self.assertEqual(choices[0].label, self.choice.label)
        with self.assertRaises(ActivityError):
            redeem("phone", self.http, self.session, {}, choices[0], 1, role)
        self.activity.call.assert_called_once_with("414203")

    @patch("activity_rewards.available_activities", return_value={})
    def test_closed_since_confirmation_stops_exchange(self, catalog):
        with self.assertRaisesRegex(ActivityError, "截止"):
            self.phone()
        self.activity.call.assert_not_called()

    @patch("activity_rewards.query_xinyue_choices")
    @patch("activity_rewards.redeem_xinyue")
    def test_xinyue_read_only_and_manual_draw(self, draw, query):
        query.return_value = "未组队", [], "43:456"
        self.assertFalse(query_choices("xinyue", self.http, self.session, {})[1])
        query.return_value = "已组队", [Choice("荣耀镖局抽奖", "draw", 1, "张抽奖券", 3)], "43:456"
        _, choices, role = query_choices("xinyue", self.http, self.session, {})
        draw.assert_not_called()
        self.assertEqual(choices[0].maximum, 3)
        redeem("xinyue", self.http, self.session, {}, choices[0], 2, role)
        draw.assert_called_once_with(self.http, self.session, {}, choices[0], 2, role,
                                     reserve=0, assets={}, before_submit=None)
