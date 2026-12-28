"""模拟心悦特权页和角色服务响应，检查查询与领奖边界。"""
import json
from unittest import TestCase
from unittest.mock import Mock

from activity_benefits import run_benefits
from activity_http import ActivityError
from activity_xinyue import draw_xinyue, query_xinyue_status, run_xinyue_recovery


class XinyueTests(TestCase):
    def setUp(self):
        self.session = {"uin": "123456"}
        self.config = {"web_cookie": "uin=o123456; acctype=qc; openid=mockid; access_token=offline; appid=1105742785"}
        self.http = Mock()
        self.http.request.side_effect = self.respond
        self.calls = []
        self.role = {"role_id": "123", "area_id": 1, "game_open_id": "123456"}
        self.results = {"131053": {"value": 4}, "131111": {"num": "2"},
                        "131049": {"remain": "50"}, "131050": {"remain": 10},
                        "131051": {"remain": 3}}
        self.summary = {"actions": [], "pending": []}

    def respond(self, method, url, *, headers, **options):
        self.assertNotIn("Cookie", headers)
        body = options["json"]
        if url.endswith("/GetBindRole"):
            self.assertEqual(body, {"game_code": "dnf", "device": "pc", "scene": "ceiba"})
            self.calls.append("role")
            value = {"ret": 0, "roles": [self.role] if self.role else []}
        else:
            self.assertEqual(url, "https://agw.xinyue.qq.com/amp2.WPESrv/WPEIndex")
            self.assertEqual(body["role"], self.role)
            self.assertEqual(body["act_id"], "15488")
            flow = body["flow_id"]
            self.calls.append(flow)
            inner = {"ret": 0, **self.results.get(flow, {"remain": 0})}
            value = {"ret": 0, "data": json.dumps(inner)}
        return Mock(is_redirect=False, text=json.dumps(value))

    def execute(self, check_only=False):
        self.calls.clear()
        run_benefits(self.http, "xinyue", self.session, self.config, self.summary, check_only)

    def test_read_only(self):
        self.execute(check_only=True)
        self.http.request.assert_not_called()
        result = query_xinyue_status(self.http, self.session, self.config)
        self.assertEqual(result, {"level": 4, "member": "心悦 VIP2", "team_size": 2,
                                  "points": 50, "coins": 10, "tickets": 3})
        self.assertEqual(self.calls, ["role", "131053", "131111", "131049", "131050", "131051"])

    def test_gift_tiers_and_all_escorts(self):
        for levels, gifts in [((1, 2), []), ((10,), ["130718", "130745"]), ((3,), ["130742", "130746"]),
                              ((4, 5), ["130743", "130785"]), ((6, 7), ["130744", "130786"])]:
            for level in levels:
                self.results["131053"] = {"value": str(level)}
                self.execute()
                escorts = ["131666", "131323", "131665", "131322", "131664", "131305", "131432"] if gifts else []
                self.assertEqual(self.calls, ["role", "131053", "131111", "130233", "131143", *gifts,
                                              *escorts, "131049", "131050", "131051"])
        self.assertFalse(self.summary["pending"])

    def test_zero_escort_counter_does_not_abort_eligible_member(self):
        self.results["131666"] = {"ret": 40006, "msg": "剩余量不满足"}
        self.execute()
        self.assertIn("131323", self.calls)
        self.assertIn("131432", self.calls)
        self.assertFalse(self.summary["pending"])

    def test_receipts_exclude_already_received_ineligible_and_unknown_rebates(self):
        self.results.update({"131111": {"num": 1}, "130743": {"ret": 40006, "msg": "已经领取"},
                             "130785": {"ret": 40006, "msg": "未满足领取条件"}})
        for reply in ({}, {"remain": 18}, {"amount": 0}, {"rebateAmount": "0"},
                      {"msg": "暂无可领取的返利", "amount": 2}, {"ret": 40006, "msg": "暂无可领取的返利"}):
            self.summary = {"actions": [], "pending": []}
            self.results["131143"] = reply
            self.execute()
            self.assertEqual(self.summary["receipts"], ["每日礼包"])
        self.results.update({"130233": {"msg": "今日已领取"}, "131143": {"rebateAmount": "10"}})
        self.summary = {"actions": [], "pending": [], "receipts": ["其他活动"]}
        self.execute()
        self.assertEqual(self.summary["receipts"], ["其他活动", "返利勇士币"])

    def test_incomplete_team_never_joins_or_draws(self):
        self.results["131111"] = {"num": 1}
        self.execute()
        self.assertEqual(self.calls[:3], ["role", "131053", "131111"])
        self.assertEqual(self.calls[-3:], ["131049", "131050", "131051"])
        self.assertIn("未找到可组队的本机账户", str(self.summary["pending"]))
        with self.assertRaisesRegex(ActivityError, "两人组队"):
            draw_xinyue(self.http, self.session, self.config, 1)
        self.assertNotIn("131324", self.calls)

    def test_expired_invite_keeps_independent_gifts_and_never_joins_anyone_else(self):
        self.config["xinyue_invitation"] = "DNFabcdef"
        self.results["131111"] = {"num": 0}
        self.results["131114"] = {"teamInfo": {"teamCode": "DNFabcdef", "teamLimit": 2, "teamMemberNum": 2}}
        self.execute()
        self.assertIn("邀请码已失效或队伍已满", str(self.summary["pending"]))
        self.assertEqual(len(self.summary["pending"]), 1)
        self.assertIn("130233", self.calls)
        self.assertIn("131143", self.calls)
        self.assertTrue({"131103", "131113", "131323", "131432"}.isdisjoint(self.calls))

    def test_team_rate_limit_stops_before_gift_claims(self):
        self.config["xinyue_invitation"] = "DNFabcdef"
        self.results["131111"] = {"num": 0}
        self.results["131114"] = {"ret": 429}
        with self.assertRaises(ActivityError):
            self.execute()
        self.assertEqual(self.calls[-1], "131114")
        self.assertNotIn("130233", self.calls)

    def test_skip_finished_escort_and_never_auto_draw(self):
        self.results["131665"] = {"remain": "1"}
        self.execute()
        self.assertNotIn("131322", self.calls)
        self.assertNotIn("131324", self.calls)

    def test_marks_only_unmet_escort_conditions_for_recovery(self):
        self.results["131432"] = {"ret": 40006, "msg": "条件未达成"}
        for ret, message, expected in ((40006, "今日疲劳消耗不足", True), (40006, "在线时长不足", True),
                                       (2003, "条件未达成", True), (40006, "已经领取", False),
                                       (40006, "活动异常", False), (40006, "操作频繁", False),
                                       (429, "条件未达成", False), (401, "未满足条件", False)):
            self.summary = {"actions": [], "pending": []}
            self.results["131323"] = {"ret": ret, "msg": message}
            self.execute()
            self.assertEqual(self.summary.get("escort_pending", False), expected, message)
            self.assertNotIn("高级运镖", str(self.summary.get("receipts")))

    def test_recovery_only_attempts_incomplete_escorts(self):
        self.results.update({"131666": {"remain": 1}, "131664": {"remain": "1"}})
        run_xinyue_recovery(self.http, self.session, self.config, self.summary)
        self.assertEqual(self.calls, ["role", "131111", "131053", "131666", "131665", "131322", "131664"])
        self.assertEqual(self.summary["receipts"], ["中级运镖（绑定角色消耗 50 点疲劳）"])
        self.calls.clear()
        self.results["131665"] = {"remain": 1}
        run_xinyue_recovery(self.http, self.session, self.config, self.summary)
        self.assertEqual(self.calls, ["role", "131111", "131053", "131666", "131665", "131664"])
        self.assertEqual(len(self.summary["receipts"]), 1)

    def test_recovery_never_binds_forms_team_or_claims_without_eligibility(self):
        self.results["131053"] = {"value": 2}
        run_xinyue_recovery(self.http, self.session, self.config, self.summary)
        self.assertEqual(self.calls, ["role", "131111", "131053"])
        self.calls.clear()
        self.results["131111"] = {"num": 1}
        run_xinyue_recovery(self.http, self.session, self.config, self.summary)
        self.assertEqual(self.calls, ["role", "131111"])
        self.calls.clear()
        self.role = None
        with self.assertRaises(ActivityError):
            run_xinyue_recovery(self.http, self.session, self.config, self.summary)
        self.assertEqual(self.calls, ["role"])
        self.assertNotIn("receipts", self.summary)

    def test_explicit_draw_checks_each_balance_and_stops_on_error(self):
        for count in (False, 0, 31, "1"):
            with self.assertRaises(ActivityError):
                draw_xinyue(self.http, self.session, self.config, count)
        self.http.request.assert_not_called()
        with self.assertRaisesRegex(ActivityError, "不足"):
            draw_xinyue(self.http, self.session, self.config, 4)
        self.assertNotIn("131324", self.calls)
        with self.assertRaisesRegex(ActivityError, "余额异常"):
            draw_xinyue(self.http, self.session, self.config, 2)
        self.assertEqual(self.calls.count("131324"), 1)
        self.calls.clear()
        self.results["131324"] = {"ret": 40006, "msg": "抽奖券不足 offline"}
        with self.assertRaisesRegex(ActivityError, "抽奖券不足") as error:
            draw_xinyue(self.http, self.session, self.config, 2)
        self.assertEqual(self.calls.count("131324"), 1)
        self.assertNotIn("offline", str(error.exception))

    def test_explicit_draw_only_uses_confirmed_count(self):
        def draw_response(*args, **kwargs):
            if kwargs["json"].get("flow_id") == "131324":
                self.results["131051"]["remain"] -= 1
            return self.respond(*args, **kwargs)
        self.http.request.side_effect = draw_response
        guard = Mock()
        result = draw_xinyue(self.http, self.session, self.config, 2, before_submit=guard)
        self.assertEqual(guard.call_count, 2)
        self.assertIn("从 3 张减至 1 张", result)
        self.assertEqual(self.calls, ["role", "131111", "131051", "131324", "131051", "131324", "131051"])

    def test_invalid_binding_tier_or_account_no_writes(self):
        self.results["131053"] = {"value": 8}
        with self.assertRaises(ActivityError):
            self.execute()
        self.assertEqual(self.calls, ["role", "131053"])
        self.role["game_open_id"] = "654321"
        with self.assertRaises(ActivityError):
            self.execute()
        self.assertEqual(self.calls, ["role"])
        self.role = None
        with self.assertRaises(ActivityError):
            self.execute()
        self.assertEqual(self.calls, ["role"])
        self.session["uin"] = "654321"
        with self.assertRaises(ActivityError):
            self.execute()
        self.assertFalse(self.calls)

    def test_rate_limited_and_expired_stop_without_retry(self):
        for result in ({"ret": 40006, "msg": "操作过于频繁"}, {"ret": 401}, {"ret": 429}):
            self.results["131143"] = result
            self.execute()
            self.assertEqual(self.calls[-1], "131143")
            self.assertEqual(self.calls.count("131143"), 1)
            self.assertTrue(self.summary["pending"])
