"""编年史只读目录及兑换、抽奖限额。全程不访问真实账户。"""
from unittest import TestCase
from unittest.mock import Mock, call, patch

from activity_chronicle_rewards import query_fragment_catalog, run_fragment_rewards
from activity_http import ActivityError, AssistantAuthError


def top(points=55, **extra):
    return {"returnCode": 0, "data": {"point": points, "level": 4, **extra}}


def items(**extra):
    return {"code": 200, "gifts": [{
        "sName": "装备提升礼盒", "sLbcode": "ex_0003", "iCard": "30", "iNum": "3",
        "iLevel": "2", "isLock": 0, "usedNum": 0, **extra,
    }]}


def pool(cost="10"):
    return {"code": 200, "gifts": [{"sLbCode": "lottery_0007", "iCard": cost}]}


class FragmentTests(TestCase):
    def setUp(self):
        self.summary = {"actions": [], "pending": []}
        self.settings = {"fragment_item": "ex_0003", "fragment_cost": 30, "fragment_draws": 3}
        self.api = Mock()
        self.enterContext(patch("activity_chronicle_rewards.sleep"))

    def execute(self, *responses, check_only=False, **overrides):
        self.api.reset_mock()
        self.api.side_effect = responses
        self.summary = {"actions": [], "pending": []}
        run_fragment_rewards(self.summary, {**self.settings, **overrides}, check_only, call=self.api)
        return [request for request in self.api.call_args_list if request.args[1].startswith("/peak/send/")]

    def test_disabled_does_nothing(self):
        run_fragment_rewards(self.summary, {}, call=self.api)
        self.api.assert_not_called()

    def test_read_only_queries_current_balance_and_per_account_limit(self):
        self.assertEqual(self.execute(top("40"), items(usedNum="2"), check_only=True), [])
        self.assertEqual(self.api.call_args_list, [
            call("POST", "/yoyo/dnf/getuseractivitytopinfo"), call("GET", "/peak/list/exchange")])
        self.assertEqual(self.summary["fragment_catalog"], {
            "points": 40, "level": 4, "items": [{"id": "ex_0003", "name": "装备提升礼盒",
              "cost": 30, "level": 2, "limit": 3, "used": 2, "locked": False}]})

    def test_exchange_once_then_confirmed_draws(self):
        writes = self.execute(top(), items(), {"code": 200}, top(25), items(usedNum=1), pool(),
                              {"code": 200, "giftName": "A", "money": 25, "value": 15},
                              {"code": 200, "giftName": "B", "money": "15", "value": "5"}, fragment_draws=2)
        self.assertEqual(writes, [
            call("GET", "/peak/send/exchange", {"exNum": "1", "iCard": "30", "amsid": "ex_0003",
                 "iNum": "3", "isLock": "0"}),
            *[call("GET", "/peak/send/lottery", {"amsid": "lottery_0007", "iCard": "10"})] * 2])
        self.assertEqual(self.summary["fragment_catalog"]["points"], 5)
        self.assertEqual(self.summary["pending"], [])

    def test_balance_changed_since_confirmation_never_draws_partial_count(self):
        self.assertFalse(self.execute(top(29), items(), fragment_item="", fragment_draws=3))
        self.assertIn("未开始抽奖", str(self.summary["pending"]))
        self.assertEqual(self.api.call_count, 2)

    def test_draw_count_capped_even_if_exchange_already_at_limit(self):
        writes = self.execute(top(), items(usedNum=3), pool(),
                              {"code": 200, "giftName": "A", "money": 55, "value": 45}, fragment_draws=1)
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0].args[1], "/peak/send/lottery")

    def test_invalid_catalog_or_unmet_requirements_keep_balance(self):
        for balance, goods in ((top(29), items()), (top(), items(iLevel="5")), (top(), items(iCard="40")),
                               (top(), items(isLock=1)), (top(), items(usedNum=None)),
                               (top(), items(SubGifts=[{}])), (top(), items(sLbcode="ex_0004")),
                               (top(isClose=True), items()), (top(False), items()), (top(), {"code": 500})):
            with self.subTest(balance=balance, goods=goods):
                self.assertFalse(self.execute(balance, goods))
                self.assertTrue(self.summary["pending"])

    def test_ambiguous_exchange_stops_further_spending(self):
        for reply in (TimeoutError(), {"code": 500}, {"code": 200}):
            with self.subTest(reply=reply):
                self.assertEqual(len(self.execute(top(), items(), reply, top(), items())), 1)
                self.assertTrue(self.summary["pending"])

    def test_no_draw_when_price_unknown_or_balance_too_low(self):
        for response in (pool("11"), {"gifts": []}, {}, {"gifts": [{"sLbCode": "other", "iCard": 10}]}):
            self.assertFalse(self.execute(top(), items(), response, fragment_item=""))
            self.assertTrue(self.summary["pending"])
        self.assertFalse(self.execute(top(9), items(), fragment_item=""))
        self.assertTrue(self.summary["pending"])

    def test_draw_timeout_or_inconsistent_receipt_no_retry(self):
        for result in (TimeoutError(), {"code": 200, "giftName": "A", "money": 55, "value": 44}, {}):
            self.assertEqual(len(self.execute(top(), items(), pool(), result, fragment_item="")), 1)
            self.assertTrue(self.summary["pending"])

    def test_auth_expired_and_duplicate_ids(self):
        self.assertFalse(self.execute(AssistantAuthError("请重新登录")))
        self.assertTrue(self.summary["auth_expired"])
        self.api.side_effect = [top(), {"gifts": items()["gifts"] * 2}]
        with self.assertRaises(ActivityError):
            query_fragment_catalog(self.api)
