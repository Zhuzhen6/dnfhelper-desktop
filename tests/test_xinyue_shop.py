"""模拟官网公开目录和心悦业务结果，无真实资产变更。"""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from activity_http import ActivityError
from activity_xinyue_shop import _goods, query_xinyue_choices, redeem_xinyue


class XinyueShopTests(TestCase):
    def setUp(self):
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.session = {"uin": "123456"}
        self.config = {"web_cookie": "uin=o123456; acctype=qc; openid=test; access_token=offline; appid=1105742785"}
        self.http = Mock()
        self.price_table = ('<button data-flow-id="130821">装备提升礼盒 30 勇士币 兑换</button>'
                            '<li data-flowid="131698"><span>装备提升礼盒</span>10成就点</li>')
        self.catalog = Mock(is_redirect=False, status_code=200, content=self.price_table.encode())
        self.http.request.return_value = self.catalog
        self.role = {"role_id": "543", "area_id": 8, "game_open_id": "123456"}
        self.amounts = {"131049": 60, "131050": 100, "131051": 3}
        self.writes = []
        self.level = 4
        self.assets = {}
        self.before = Mock()
        self.service = self.enterContext(patch("activity_xinyue.ceiba_request", side_effect=self.reply))

    def reply(self, http, key, values, flow, **kwargs):
        if flow == "GetBindRole":
            return {"roles": [self.role]}
        if flow == "131053":
            return {"value": self.level}
        if flow == "131111":
            return {"num": 2}
        if flow in self.amounts:
            return {"remain": self.amounts[flow]}
        self.writes.append(flow)
        if flow == "130821":
            self.amounts["131050"] -= 30
        elif flow == "131698":
            self.amounts["131049"] -= 10
        elif flow == "131324":
            self.amounts["131051"] -= 1
        else:
            self.fail("访问了目录外的写流程")
        return {"ret": 0}

    def query(self):
        text, choices, self.lock = query_xinyue_choices(self.http, self.session, self.config, assets=self.assets)
        return text, {choice.key: choice for choice in choices}

    def redeem(self, choice, **kwargs):
        return redeem_xinyue(self.http, self.session, self.config, choice, 1, self.lock, assets=self.assets,
                             before_submit=self.before, **kwargs)

    def test_reference_catalog_matches_each_tier(self):
        flows = {row[1] for level in range(1, 8) for row in _goods(level)}
        self.assertEqual(len(flows), 69)
        self.assertFalse(any(row[1] == "133164" for row in _goods(3)))
        self.assertIn("133164", [row[1] for row in _goods(4)])
        self.assertNotIn("133164", [row[1] for row in _goods(10)])

    def test_unavailable_prices_leave_balance_and_draw_available(self):
        self.http.request.side_effect = ActivityError("HTTP 567")
        info, choices = self.query()
        self.assertIn("参考价未核验", info)
        self.assertEqual(self.assets["xinyue_coins"], 100)
        self.assertFalse(self.writes)
        self.assertTrue(all(c.maximum == 0 for key, c in choices.items() if key != "draw"))
        with self.assertRaises(ActivityError):
            self.redeem(choices["coins:130821"])
        with self.assertRaises(ActivityError):
            self.redeem(choices["draw"], reserve=3)
        self.before.assert_not_called()
        self.redeem(choices["draw"], reserve=2)
        self.before.assert_called_once()
        self.assertEqual(self.assets["xinyue_tickets"], 2)
        self.assertEqual(self.writes, ["131324"])

    def test_no_tickets_still_offers_future_draw_plan(self):
        self.amounts["131051"] = 0
        _, choices = self.query()
        self.assertEqual(choices["draw"].maximum, 0)
        with self.assertRaises(ActivityError):
            self.redeem(choices["draw"])
        self.before.assert_not_called()
        self.assertFalse(self.writes)

    def test_verified_prices_charge_correct_balances_after_reserve_check(self):
        _, choices = self.query()
        self.assertEqual(self.lock, "8:543")
        self.assertEqual(self.assets["xinyue_team"], 2)
        self.assertEqual(self.assets["xinyue_level"], "心悦 VIP2")
        self.assertFalse(self.writes)
        with self.assertRaises(ActivityError):
            self.redeem(choices["coins:130821"], reserve=71)
        self.before.assert_not_called()
        self.redeem(choices["coins:130821"], reserve=70)
        self.redeem(choices["points:131698"], reserve=50)
        self.assertEqual(self.before.call_count, 2)
        self.assertEqual(self.writes, ["130821", "131698"])
        self.assertEqual(self.assets["xinyue_coins"], 70)
        self.assertEqual(self.assets["xinyue_points"], 50)

    def test_changed_role_label_cost_or_untrusted_price_never_submitted(self):
        _, choices = self.query()
        choice = choices["coins:130821"]
        for altered in (replace(choice, label="错误"), replace(choice, cost=1), replace(choice, unit="成就点"),
                        replace(choice, key="coins:131324")):
            with self.assertRaises(ActivityError):
                self.redeem(altered)
        for page in (self.price_table * 2, self.price_table.replace("30 勇士币", "99 勇士币"),
                     self.price_table.replace("30 勇士币", "30 成就点"), self.price_table.replace("装备", "武器")):
            self.catalog.content = page.encode()
            with self.assertRaises(ActivityError):
                self.redeem(choice)
        self.catalog.content = self.price_table.encode()
        self.role["role_id"] = "544"
        with self.assertRaises(ActivityError):
            self.redeem(choice)
        with self.assertRaises(ActivityError):
            self.redeem(choices["draw"])
        self.assertFalse(self.writes)
        self.before.assert_not_called()

    def test_timeout_stops_without_repeat(self):
        _, choices = self.query()
        def timeout(*args, **kwargs):
            result = self.reply(*args, **kwargs)
            if args[3] == "130821":
                raise requests.Timeout()
            return result

        self.service.side_effect = timeout
        with self.assertRaisesRegex(ActivityError, "勿重复提交"):
            self.redeem(choices["coins:130821"])
        self.assertEqual(self.writes, ["130821"])
