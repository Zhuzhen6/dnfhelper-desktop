"""道聚城仅使用模拟响应，不访问实际账户。"""
import json
from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from activity_daoju import (BALANCE, EXCHANGE, SIGN, TASKS, daoju_choices, exchange_daoju,
                            run_daoju, run_daoju_recovery)
from activity_http import ActivityError


def response(data, variable=""):
    text = json.dumps(data)
    if variable:
        text = f"var {variable} = {text};"
    return Mock(text=text, is_redirect=False)


def task(key, current=1, needed=1, status=1):
    return {"iruleId": key, "iCurrentNum": current, "iCompleteNum": needed, "iStatus": status}


class DaojuTests(TestCase):
    def setUp(self):
        self.http = Mock()
        self.session = {"uin": "123456"}
        self.config = {"daoju_cookie": "uin=o123456; skey=offline"}
        self.summary = {"actions": [], "pending": []}
        self.enterContext(patch("activity_daoju.beijing_now", return_value=datetime(2028, 2, 29)))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.days = 7
        self.today = [(1, 0)]
        self.sign_response = response({"flowRet": {"iRet": 10001, "sMsg": "今日已签到"}})
        self.flows = []
        self.tasks = []
        self.balance = 10
        self.http.request.side_effect = self.respond
        self.product = {"iGoodsId": "3088", "iPrice": "5", "sGoodsName": "调整箱", "sBizCode": "dnf",
                        "iType": "26", "iActionId": "2594", "iPlugId": "9800", "judou_type": "dh",
                        "iPubStatus": "1", "iStatus": "1", "iJfPrice": "0", "dtBeginTime": "2021-01-01",
                        "dtEndTime": "2030-01-01"}
        self.http.json.return_value = {"status": 0, "data": {"list": {"dh_3088": self.product}}}
        self.role = self.enterContext(patch("activity_daoju.default_role",
                                            return_value={"sArea": "43", "sRoleId": "100", "sRoleName": "test"}))

    def respond(self, method, url, params, data, headers):
        self.assertEqual(headers["Cookie"], self.config["daoju_cookie"])
        if url == SIGN:
            self.assertEqual(method, "POST")
            self.assertEqual(data["month"], "202802")
            flow = data["iFlowId"]
            self.flows.append(flow)
            if flow == "153729":
                signed, claimed = self.today.pop(0)
                return response({"flowRet": {"iRet": 0, "sOutValue1": signed, "sOutValue2": claimed}})
            if flow == "96939":
                if isinstance(self.sign_response, Exception):
                    raise self.sign_response
                return self.sign_response
            if flow == "321961":
                return response({"modRet": {"iRet": 0, "jData": {"monthNum": self.days}}})
            return response({"ret": 0})
        if url == TASKS:
            if params["optype"] == "get_usertask_list":
                day = [task("100066"), task("100040", 0), task("302124", status=2), task("unknown")]
                chest = {"silver": task("100001", 20 if self.tasks else 10, 20), "gold": task("100002", 20, 35)}
                return response({"ret": 0, "data": {"list": {"day": day}, "chest_list": chest}})
            self.tasks.append(params["iruleId"])
            return response({"ret": "0"})
        if url == BALANCE:
            return response({"ret": "0", "balance": {"28": str(self.balance)}}, "jsonp")
        self.assertEqual(url, EXCHANGE)
        return response({"ret": 0, "serial": "dnf-abc"}, "i_buy")

    def execute(self, check_only=False):
        run_daoju(self.http, self.session, self.config, self.summary, check_only)

    def test_already_signed_and_eligible_rewards_only(self):
        self.execute()
        self.assertEqual(self.flows, ["153729", "324410", "321961", "322021", "322036"])
        self.assertEqual(self.tasks, ["100066", "100001"])
        self.assertEqual(self.summary["daoju_balance"], self.balance)
        self.assertEqual(self.summary["receipts"], ["领取签到赠送聚豆", "累计签到 3 天", "累计签到 7 天",
                                                    "礼包达人", "活跃度银宝箱"])
        self.assertFalse(self.summary["pending"])
        self.role.assert_not_called()

    def recover(self):
        run_daoju_recovery(self.http, self.session, self.config, self.summary)

    def test_recovery_never_submits_sign_or_milestones_and_collects_new_chest(self):
        self.summary["receipts"] = ["其他活动"]
        self.summary["assets"] = {"fragments": 2}
        self.recover()
        self.assertEqual(self.flows, ["153729", "324410"])
        self.assertEqual(self.tasks, ["100066", "100001"])
        self.assertEqual(self.summary["receipts"], ["其他活动", "领取签到赠送聚豆", "礼包达人", "活跃度银宝箱"])
        self.assertEqual(self.summary["assets"], {"fragments": 2, "daoju": self.balance})
        self.assertEqual(self.summary["daoju_balance"], self.balance)
        self.role.assert_not_called()

    def test_recovery_no_sign_or_daily_gift_without_explicit_eligibility(self):
        for state in ((0, 0), (1, 1), (None, 0)):
            self.today = [state]
            self.flows.clear()
            self.recover()
            self.assertEqual(self.flows, ["153729"])
            self.assertNotIn("领取签到赠送聚豆", self.summary["receipts"])

    def test_recovery_no_receipts_for_previously_claimed_or_empty_reply(self):
        for result in ({"ret": 0, "flowRet": {"iRet": 10001, "sMsg": "已经领取"}},
                       {"ret": 0, "data": {"sMsg": "奖励已领取"}}, {}):
            self.http.request.side_effect = [
                response({"iRet": 0, "sOutValue1": 1, "sOutValue2": 0}),
                response(result),
                response({"ret": 0, "data": {"list": {"day": [task("100066", status=None),
                                                              task("100040", status=0)]}, "chest_list": []}}),
                response({"ret": 0, "balance": {"28": 0}})]
            self.recover()
            self.assertNotIn("receipts", self.summary)
            self.assertEqual(self.summary["assets"]["daoju"], 0)

    def test_recovery_stops_immediately_on_throttle_even_during_claim(self):
        for result in ({"iRet": 429}, {"iRet": -1, "sMsg": "请求频繁"}, {"iRet": -1, "sMsg": "访问人数过多"}):
            self.http.request.reset_mock()
            self.http.request.side_effect = [
                response({"iRet": 0, "sOutValue1": 1, "sOutValue2": 0}), response(result)]
            self.recover()
            self.assertEqual(self.http.request.call_count, 2)
            self.assertNotIn("receipts", self.summary)
            self.assertNotIn("daoju_balance", self.summary)

    def test_leap_year_attendance_and_unknown_sign_days(self):
        self.days = 29
        self.execute()
        self.assertEqual(self.flows[-1], "881740")
        self.days = None
        self.today = [("1", "1")]
        self.flows.clear()
        self.execute()
        self.assertEqual(self.flows, ["153729", "321961"])
        self.assertIn("天数", str(self.summary["pending"]))

    def test_read_only_never_signs_claims_or_exchanges(self):
        self.config["rewards"] = {"daoju_item": "3088"}
        self.execute(check_only=True)
        self.assertEqual(self.flows, ["153729", "321961"])
        self.assertEqual(self.tasks, [])
        self.assertEqual(self.http.request.call_count, 4)
        self.role.assert_not_called()

    def test_login_error_and_rate_limit_stop_remaining_steps(self):
        for code in (401, 429):
            self.http.request.reset_mock()
            self.http.request.side_effect = [response({"flowRet": {"iRet": code, "sMsg": "offline"}})]
            self.execute()
            self.assertEqual(self.http.request.call_count, 1)
            self.assertNotIn("offline", str(self.summary))

    def test_mismatched_qq_stops_before_network(self):
        self.session["uin"] = "654321"
        with self.assertRaises(ActivityError):
            self.execute()
        self.http.request.assert_not_called()

    def test_server_busy_message_stops_even_when_error_number_is_generic(self):
        self.http.request.side_effect = [response({"iRet": -1, "sMsg": "目前访问人数过多！请稍后再试！谢谢！"})]
        self.execute()
        self.assertEqual(self.http.request.call_count, 1)
        self.assertIn("人数过多", str(self.summary["pending"]))

    def test_busy_then_confirmed_never_resubmits(self):
        self.today = [("0", "0"), ("1", "0")]
        self.sign_response = response({"flowRet": {"iRet": -1, "sMsg": "目前访问人数过多！请稍后再试！"}})
        self.execute()
        self.assertEqual(self.flows, ["153729", "96939", "153729", "324410", "321961", "322021", "322036"])
        self.assertFalse(self.summary["pending"])

    def test_busy_then_unsigned_preserves_monthly_and_task_claims(self):
        self.today = [(0, 0), (0, 0)]
        self.sign_response = response({"iRet": -1, "sMsg": "访问人数过多"})
        self.execute()
        self.assertEqual(self.flows, ["153729", "96939", "153729", "321961", "322021", "322036"])
        self.assertIn("掌上道聚城", str(self.summary["pending"]))
        self.assertEqual(self.tasks, ["100066", "100001"])

    def test_timeout_rechecks_only_and_skips_already_claimed(self):
        self.today = [(0, 0), (1, 1)]
        self.sign_response = requests.Timeout()
        self.execute()
        self.assertEqual(self.flows, ["153729", "96939", "153729", "321961", "322021", "322036"])
        self.assertFalse(self.summary["pending"])

    def test_unknown_state_does_not_sign_or_claim_daily(self):
        self.today = [(None, 0)]
        self.execute()
        self.assertEqual(self.flows, ["153729", "321961", "322021", "322036"])
        self.assertIn("未确认今日", str(self.summary["pending"]))

    def test_explicit_rate_limit_is_not_busy_recheck(self):
        self.today = [(0, 0)]
        self.sign_response = response({"iRet": 429, "sMsg": "访问人数过多"})
        self.execute()
        self.assertEqual(self.flows, ["153729", "96939"])
        self.assertEqual(self.http.request.call_count, 2)

    def test_submit_success_requires_confirmation(self):
        self.today = [(0, 0), (0, 0)]
        self.sign_response = response({"iRet": 0})
        self.execute()
        self.assertIn("未签到", str(self.summary["pending"]))
        self.assertEqual(self.flows.count("96939"), 1)
        self.assertNotIn("324410", self.flows)

    def test_only_live_bean_goods_and_one_order(self):
        for field, value in (("iType", "25"), ("sAppName", "pcshow"), ("dtEndTime", "2027-01-01"),
                             ("iJfPrice", "1"), ("sBizCode", "cf"), ("iPubStatus", 0)):
            self.http.json.return_value["data"]["list"][field] = {**self.product, field: value}
        choices = daoju_choices(self.http)
        self.assertEqual(list(choices.values()), ["调整箱 · 5 聚豆"])
        label = exchange_daoju(self.http, self.session, self.config, next(iter(choices)))
        self.assertEqual(label, "调整箱 · 5 聚豆")
        orders = [c.kwargs["params"] for c in self.http.request.call_args_list if c.args[1] == EXCHANGE]
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["iGoodsSeqId"], "3088")
        self.assertEqual(orders[0]["lRoleId"], "100")
        self.assertEqual(orders[0]["buynum"], "1")

    def test_price_change_and_insufficient_balance_stop_before_order(self):
        key = next(iter(daoju_choices(self.http)))
        self.product["iPrice"] = "6"
        with self.assertRaisesRegex(ActivityError, "价格"):
            exchange_daoju(self.http, self.session, self.config, key)
        self.balance = 2
        self.product["iPrice"] = "5"
        with self.assertRaisesRegex(ActivityError, "不足"):
            exchange_daoju(self.http, self.session, self.config, key)
        self.assertFalse(any(c.args[1] == EXCHANGE for c in self.http.request.call_args_list))

    def test_ambiguous_order_is_never_retried(self):
        key = next(iter(daoju_choices(self.http)))
        self.http.request.side_effect = [response({"ret": 0, "balance": {"28": 10}}), requests.Timeout()]
        with self.assertRaisesRegex(ActivityError, "勿重复"):
            exchange_daoju(self.http, self.session, self.config, key)
        self.assertEqual(self.http.request.call_count, 2)
