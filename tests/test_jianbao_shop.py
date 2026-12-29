"""仅用临时账户及模拟活动响应验证单件灵石兑换。"""
import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from activity_auto_rewards import slot_for
from activity_http import ActivityError, ActivityHttp
from activity_jianbao import ENDPOINT, KEY, MILESTONES, TASKS, query_shop, redeem_stone, run_jianbao
from desktop_storage import write_json


class JianbaoShopTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 29)))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.session = {"uin": "123456", "userId": "42", "token": "offline", "roleConfirmed": True,
                        "sPartition": "32", "areaId": "1", "sRoleId": "748", "uniqueRoleId": "10074",
                        "roleName": "测试角色", "serverName": "测试区"}
        write_json(self.path / "session.json", self.session)
        self.key = "treasure_ex_35000_qb50"
        self.row = {"id": self.key, "point": 30000, "rewardList": [{"name": "50Q币", "num": 1}],
                    "userPickedCount": 0, "userLimit": 1, "userLimitReached": False,
                    "totalPickedCount": 2, "totalLimit": 100, "totalLimitReached": False, "canRedeem": True}
        self.info = {"stone": 35000, "exchangeList": [self.row]}
        self.http = ActivityHttp()
        self.addCleanup(self.http.session.close)
        self.http.request = Mock(side_effect=self.respond)
        self.calls = []
        self.after = {"stone": 5000, "used": 1}

    def respond(self, method, url, *, data):
        self.assertEqual(method, "POST")
        action = url.removeprefix(ENDPOINT)
        self.calls.append(action)
        if action == "getInfo":
            result = self.info
        elif action == "exchange":
            self.assertEqual(data["rewardId"], self.key)
            if self.after is None:
                raise TimeoutError
            self.info["stone"] = self.after["stone"]
            self.row.update(userPickedCount=self.after["used"], userLimitReached=bool(self.after["used"]),
                            totalPickedCount=100, totalLimitReached=True, canRedeem=False)
            result = {"stone": 5000, "pickupCount": 1}
        else:
            self.fail(f"意外请求 {action}")
        return Mock(is_redirect=False, text=json.dumps({"result": 0, "returnCode": 0, "data": result}))

    def read_item(self):
        balance, items = query_shop(self.http, self.session)
        return items[self.key], balance

    def test_price_comes_from_point_not_id_and_stock_can_change(self):
        item, balance = self.read_item()
        self.assertEqual((item.key, item.name, item.cost, item.used, item.limit, item.stock),
                         (self.key, "50Q币", 30000, 0, 1, 98))
        self.assertEqual((item.status, item.available, balance), ("可兑换", True, 35000))
        self.row["totalPickedCount"] = 99
        self.assertEqual(redeem_stone(self.http, self.path, self.session, item, balance), 5000)
        self.assertEqual(self.calls, ["getInfo", "getInfo", "exchange", "getInfo"])

    def test_unavailable_statuses_block_exchange(self):
        for balance, change, status in (
                (29999, {}, "还差 1"),
                (35000, {"totalPickedCount": 100, "totalLimitReached": True}, "已售罄"),
                (35000, {"userPickedCount": 1, "userLimitReached": True}, "已达限购"),
                (35000, {}, "暂不可兑")):
            with self.subTest(status=status):
                self.info.update(stone=balance, exchangeList=[{**self.row, **change, "canRedeem": False}])
                item, amount = self.read_item()
                self.assertEqual((item.status, item.available), (status, False))
                with self.assertRaises(ActivityError):
                    redeem_stone(self.http, self.path, self.session, item, amount)
        self.assertNotIn("exchange", self.calls)

    def test_no_automatic_exchange_even_when_affordable(self):
        item, _ = self.read_item()
        with self.assertRaises(ActivityError):
            slot_for(KEY, item)
        self.info.update(remainTimes=0, usedTimes=105, taskList=[{"id": k, "status": 2} for k in TASKS],
                         cumRewardList=[{"id": k, "status": 2, "conditionVal": v} for k, v in MILESTONES.items()])
        run_jianbao(self.http, self.session, {"actions": [], "pending": []}, check_only=False, draw=True)
        self.assertEqual(self.calls, ["getInfo", "getInfo"])

    def test_account_or_role_change_stops_before_request(self):
        item, balance = self.read_item()
        for field in ("uin", "userId", "sPartition", "areaId", "sRoleId", "uniqueRoleId",
                      "roleName", "serverName", "roleConfirmed"):
            with self.subTest(field=field), self.assertRaises(ActivityError):
                value = False if field == "roleConfirmed" else "987654"
                write_json(self.path / "session.json", {**self.session, field: value})
                redeem_stone(self.http, self.path, self.session, item, balance)
        self.assertEqual(self.calls, ["getInfo"])

    def test_changed_offer_or_balance_blocks_exchange(self):
        self.row["userLimit"] = 3  # 已兑件数增加时仍有购买资格，也应重新确认。
        item, balance = self.read_item()
        for change in ({"point": 29000}, {"rewardList": [{"name": "其他奖励", "num": 1}]},
                       {"userLimit": 2}, {"userPickedCount": 1}, {"totalPickedCount": 100},
                       {"canRedeem": False}, {"id": "treasure_ex_35000_amplify"}, {"stone": 35001}):
            with self.subTest(change=change), self.assertRaises(ActivityError):
                self.info.update(stone=change.get("stone", balance), exchangeList=[{**self.row, **change}])
                redeem_stone(self.http, self.path, self.session, item, balance)
        self.assertNotIn("exchange", self.calls)

    def test_exchange_timeout_is_not_retried(self):
        item, balance = self.read_item()
        self.after = None
        with self.assertRaises(ActivityError):
            redeem_stone(self.http, self.path, self.session, item, balance)
        self.assertEqual(self.calls.count("exchange"), 1)

    def test_failed_verification_never_resubmits(self):
        item, balance = self.read_item()
        for stone, used in ((5001, 1), (5000, 0), (5000, 2)):
            with self.subTest(stone=stone, used=used):
                self.info["stone"] = balance
                self.row.update(userPickedCount=0, userLimitReached=False, canRedeem=True,
                                totalPickedCount=2, totalLimitReached=False)
                self.calls.clear()
                self.after.update(stone=stone, used=used)
                with self.assertRaises(ActivityError):
                    redeem_stone(self.http, self.path, self.session, item, balance)
                self.assertEqual(self.calls, ["getInfo", "exchange", "getInfo"])
