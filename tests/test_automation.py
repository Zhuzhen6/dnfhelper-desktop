"""从桌面工作进程入口验证定时、补领和授权边界。"""
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from activity_auto_rewards import load_plans, make_plan, save_plan
from activity_catalog import BEIJING
from activity_config import default_config, load_config, save_config, save_daoju_authorization
from activity_http import ActivityError
from activity_ide import IdeActivity
from activity_rewards import Choice
from activity_runner import run_activities
from desktop_overview import changes, read_overview, record_assets
from desktop_schedule import recovery_due
from desktop_storage import read_json, write_json
from desktop_worker import run_worker


class AutomationTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.path)}))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.now = datetime(2026, 12, 28, 20, 30, tzinfo=BEIJING)
        self.time = self.enterContext(patch("activity_catalog.beijing_now", return_value=self.now))
        self.enterContext(patch("activity_auto_rewards.beijing_now", return_value=self.now))
        self.session = {"userId": "777", "uin": "123456", "token": "simulation"}
        write_json(self.path / "session.json", self.session)
        self.config = default_config("uin=o123456; skey=offline")
        self.enable("phone")
        self.enterContext(patch("activity_http.ActivityHttp.json", return_value={}))
        self.role = ("43", "222")
        self.enterContext(patch.object(IdeActivity, "query_binding", return_value=self.role))
        self.item = Choice("测试礼盒", "2", 2, "积分")
        self.enterContext(patch("activity_rewards.phone_goods", return_value=[self.item]))
        self.state = dict(bindFlag=0, iIntegral=6, isMonthDo=0, isGetReward=1)
        self.writes = []
        self.calls = self.enterContext(patch.object(IdeActivity, "call", side_effect=self.phone))

    def enable(self, *keys):
        save_config(self.path, {**self.config, "enabled": list(keys)})

    def plan(self):
        plan = make_plan("phone", self.item, self.session, self.role, 4, 1)
        save_plan(self.path, "phone", plan)

    def phone(self, flow, **extra):
        if flow == "414203":
            return self.state.copy()
        self.writes.append(flow)
        if flow == "415424":
            self.assertEqual(extra, {"iIndex": "2"})
            self.assertTrue(load_plans(self.path)["phone"]["pending"])
            self.state["iIntegral"] -= self.item.cost
        elif flow == "415262":
            self.state["isMonthDo"] = 1
            self.state["iIntegral"] += 1
        else:
            self.fail(f"不允许的操作 {flow}")
        return {"iRet": 0}

    def run_action(self, action, expected=0):
        code = run_worker(self.path, action)
        self.assertEqual(code, expected, (self.path / "current.log").read_text())
        return read_json(self.path / "result.json")

    def test_automatic_order_then_monthly_point_once_across_restarts(self):
        self.plan()
        record_assets(self.path, {"phone_points": 6})
        first = self.run_action("run")
        self.assertEqual(first["recoverable"], [])
        self.assertEqual(first["assets"]["phone_points"], 5)
        self.assertEqual(self.writes, ["415424", "415262"])
        second = self.run_action("run:phone")
        self.assertEqual(second["last_full_run"], first["last_full_run"])
        self.assertEqual(len(second["history"]), 2)
        self.assertEqual(self.writes, ["415424", "415262"])
        self.assertEqual(load_plans(self.path)["phone"]["used"], 1)
        self.assertFalse(load_plans(self.path)["phone"]["pending"])
        day = read_overview(self.path)["days"]["2026-12-28"]
        self.assertEqual(changes(day), "手机积分 -1")
        self.assertIn("测试礼盒", str(day["receipts"]))

    def test_no_permission_read_only_recovery_and_disabled_never_spend(self):
        first = self.run_action("run", 1)
        self.assertEqual(first["recoverable"], ["phone"])
        self.plan()
        check = self.run_action("check")
        self.assertEqual(check["recoverable"], ["phone"])
        self.assertEqual(check["last_full_run"], first["last_full_run"])
        self.assertEqual(check["history"], first["history"])
        recover = self.run_action("recover", 1)
        self.assertEqual(recover["history"][0]["action"], "recover")
        self.assertEqual(recover["last_full_run"], first["last_full_run"])
        self.enable()
        self.assertEqual(self.run_action("recover"), recover)
        self.assertEqual(self.writes, [])
        self.assertEqual(load_plans(self.path)["phone"]["used"], 0)

    def test_newly_eligible_claim_without_spending_or_retry(self):
        self.run_action("run:phone", 1)
        self.state["iIntegral"] = 4
        self.plan()
        result = self.run_action("recover")
        self.assertFalse(result["recoverable"])
        self.assertEqual(result["receipts"], ["领取本月积分"])
        self.calls.reset_mock()
        self.assertEqual(self.run_action("recover"), result)
        self.calls.assert_not_called()
        self.assertEqual(self.writes, ["415262"])

    def test_lost_response_uses_current_state_and_never_repeats_monthly_claim(self):
        self.plan()
        self.state.update(iIntegral=5)

        def lose_response(flow, **extra):
            result = self.phone(flow, **extra)
            if flow == "415262":
                raise TimeoutError
            return result

        self.calls.side_effect = lose_response
        self.assertEqual(self.run_action("run", 1)["recoverable"], ["phone"])
        self.assertEqual(self.run_action("recover")["recoverable"], [])
        self.assertEqual(self.writes, ["415262"])
        self.assertFalse(load_plans(self.path)["phone"]["used"])

    def test_query_timeout_can_recheck_but_rate_limit_cannot(self):
        self.calls.side_effect = TimeoutError()
        self.assertEqual(self.run_action("run", 1)["recoverable"], ["phone"])
        self.calls.side_effect = ActivityError("请稍后重试", 429)
        self.assertFalse(self.run_action("recover", 1)["recoverable"])
        self.calls.reset_mock()
        self.run_action("recover")
        self.calls.assert_not_called()

    def test_recovery_does_not_fall_back_to_full_run_or_expired_or_unselected(self):
        previous = {"recoverable": ["phone", "forum", "gbot26", "festival26", "custom_123456"],
                    "recovery_day": "2027-01-07"}
        write_json(self.path / "result.json", previous)
        self.enable("forum", "gbot26", "festival26", "custom_123456")
        self.assertEqual(self.run_action("recover"), previous)
        self.time.return_value = datetime(2027, 1, 7, tzinfo=BEIJING)
        self.assertEqual(self.run_action("recover"), previous)
        self.calls.assert_not_called()
        self.assertEqual(self.run_action("recover:phone", 2), previous)
        with self.assertRaises(ActivityError):
            run_activities(self.path, check_only=True, recovery=True)

    def test_chronicle_pairing_only_on_write_and_details_keep_tasks_to_recheck(self):
        self.enable("chronicle")
        daily = Mock()
        daily.merged_tasks.return_value = [{"mActionId": "005", "mStatus": 0}]
        daily.run.return_value = {"actions": [], "pending": [], "assets": {"fragments": 0},
                                  "receipts": ["签到礼包"]}
        self.enterContext(patch.dict(sys.modules, {"daily": daily,
                           "peak_client": Mock(call=Mock(return_value={"data": {"point": 1}}))}))
        pair = self.enterContext(patch("activity_chronicle.auto_pair_chronicle"))
        refresh = self.enterContext(patch("activity_chronicle.refresh_partner_status"))
        self.enterContext(patch("activity_chronicle.run_chronicle_extras"))
        self.assertEqual(self.run_action("run")["recoverable"], ["chronicle"])
        pair.assert_called_once()
        self.assertEqual(self.run_action("details")["recoverable"], ["chronicle"])
        self.assertEqual(changes(read_overview(self.path)["days"]["2026-12-28"]), "碎片 +1")
        save_config(self.path, {**load_config(self.path), "chronicle_auto_pair": False})
        self.run_action("run:chronicle")
        self.assertEqual(refresh.call_count, 2)
        with patch("activity_chronicle.run_chronicle_recovery") as recover:
            result = self.run_action("recover")
            recover.assert_called_once()
            self.assertFalse(result["recoverable"])
        pair.assert_called_once()

    def test_daoju_and_xinyue_recheck_only_expected_services_and_skip_limited(self):
        self.enable("xinyue", "daoju")

        def benefit(http, key, session, config, summary, check_only, **kwargs):
            if key == "xinyue":
                summary["escort_pending"] = True
            elif key == "daoju":
                summary["needs_recovery"] = True

        with patch("activity_runner.run_benefits", side_effect=benefit):
            self.assertEqual(self.run_action("run")["recoverable"], ["xinyue", "daoju"])
        with patch("activity_xinyue.run_xinyue_recovery") as escort, \
                patch("activity_daoju.run_daoju_recovery") as daoju:
            daoju.side_effect = ActivityError("稍后重试", 429)
            self.assertFalse(self.run_action("recover", 1)["recoverable"])
            escort.assert_called_once()
            daoju.assert_called_once()

    def test_service_login_failures_distinguished_from_forum_permission(self):
        self.config["web_cookie"] = "uin=o123456"
        self.enable("forum", "daoju", "xinyue")
        with patch("activity_forum.run_forum", side_effect=ActivityError("论坛登录失效")):
            self.assertEqual(set(self.run_action("run", 1)["service_errors"]), {"daoju", "forum", "xinyue"})
        with patch("activity_forum.run_forum", side_effect=ActivityError("用户组没有权限")):
            result = self.run_action("run:forum", 1)
            self.assertEqual(set(result["service_errors"]), {"daoju", "xinyue"})
            self.assertNotIn("offline", str(result["service_errors"]))
        save_daoju_authorization(self.path, "uin=o123456; skey=mock")
        updated = read_json(self.path / "result.json")
        self.assertEqual(set(updated["service_errors"]), {"xinyue"})
        self.assertEqual(updated["history"], result["history"])

    def test_diamond_cache_requires_same_qq_and_same_day(self):
        self.state.update(isMonthDo=1)
        for uin, age in (("654321", 0), ("123456", 1), ("123456", 0)):
            write_json(self.path / "blackdiamond_result.json", {
                "expire": "2027-02-01", "updated_at": (self.now - timedelta(days=age)).timestamp(), "uin": uin})
            assets = self.run_action("run")["assets"]
            self.assertEqual("diamond" in assets, uin == "123456" and not age)

    def test_asset_only_worker_preserves_all_results(self):
        self.plan()
        first = self.run_action("check")
        log = (self.path / "current.log").read_bytes()
        for action in ("assets", "assets:login", "assets:stale"):
            with self.subTest(action=action), patch("activity_assets.refresh_assets", return_value=0) as refresh:
                self.assertEqual(self.run_action(action), first)
                refresh.assert_called_once_with(self.path, stale_only=action == "assets:stale",
                                                after_login=action == "assets:login")
                self.assertTrue((self.path / "assets.log").exists())
                self.assertEqual((self.path / "current.log").read_bytes(), log)
        self.assertEqual(self.writes, [])

    def test_quick_balance_worker_keeps_grants_and_result_untouched(self):
        first = self.run_action("check")
        self.enable("daoju")
        log = (self.path / "current.log").read_bytes()
        config = load_config(self.path)
        with patch("activity_assets.web_balance", side_effect=[None, 0, 11]) as query:
            self.assertEqual(run_worker(self.path, "daoju_web"), 4)
            self.assertEqual(run_worker(self.path, "daoju_web"), 0)
            query.assert_called_with(self.path, visible=True)
            self.assertIn("聚豆 0", (self.path / "assets.log").read_text(encoding="utf-8"))
            self.assertNotIn("daoju_web_only", read_overview(self.path))
            self.assertEqual(load_config(self.path), config)
            self.assertEqual(read_json(self.path / "result.json"), first)
            self.assertEqual((self.path / "current.log").read_bytes(), log)
            save_config(self.path, {**default_config(), "enabled": ["daoju"]})
            self.assertEqual(run_worker(self.path, "daoju_web"), 0)
            self.assertTrue(read_overview(self.path)["daoju_web_only"])
            self.assertFalse(load_config(self.path)["daoju_cookie"])
            self.enable("phone")
            self.assertEqual(run_worker(self.path, "daoju_web"), 2)
            self.assertEqual(query.call_count, 3)
        self.assertEqual(self.writes, [])

    def test_forum_worker_forces_confirmation_only_for_manual_update(self):
        with patch("activity_forum.login_forum", return_value=0) as login:
            for action in ("forum_login", "forum_login:force"):
                self.assertEqual(run_worker(self.path, action), 0)
                login.assert_called_with(self.path, force=action.endswith(":force"))

    def test_receipts_are_recorded_only_for_confirmed_results_and_retained(self):
        self.enable("gbot26")
        with patch("activity_benefits.ceiba_identity", return_value={}), \
                patch("activity_benefits.ceiba_request", return_value={"ret": 0}) as claim:
            first = self.run_action("run")
            self.assertFalse(first["completed_rewards"])
            self.assertNotIn("receipts", first)
            claim.return_value = {"ret": 0, "data": {"iRet": 0}}
            second = self.run_action("run")
            self.assertTrue(second["completed_rewards"]["gbot26"])
            self.assertEqual(len(second["receipts"]), 4)
            self.assertTrue(self.run_action("check")["completed_rewards"]["gbot26"])

    def test_refresh_without_record_keeps_history_and_does_not_repeat_charge(self):
        self.plan()
        with patch("desktop_overview.record_assets", side_effect=OSError):
            self.assertEqual(len(self.run_action("run")["history"]), 1)
        self.run_action("run")
        self.assertEqual(self.writes, ["415424", "415262"])

    def test_recovery_schedule_uses_local_clock_and_half_hour_after_full_finish(self):
        account = {"enabled": True, "last_scheduled": "2026-12-28"}
        result = {"last_full_run": "2026-12-28T21:15:00", "recoverable": ["phone"]}
        now = datetime(2026, 12, 28, 21, 45)
        self.assertTrue(recovery_due(account, result, now))
        self.assertFalse(recovery_due(account, result, now - timedelta(seconds=1)))
        self.assertFalse(recovery_due(account, result, now + timedelta(days=1)))
        self.assertFalse(recovery_due(account, {**result, "auth_expired": True}, now))
        self.assertFalse(recovery_due(account, {**result, "recoverable": []}, now))
        for change in ({"enabled": False}, {"recovery": False}, {"recovery_time": "22:00"},
                       {"last_scheduled": "2026-12-27"}, {"last_recovery": "2026-12-28"}):
            self.assertFalse(recovery_due({**account, **change}, result, now))

    def test_ledger_limits_to_31_days_and_does_not_infer_net_change_across_gaps(self):
        for day in range(33):
            self.time.return_value = self.now + timedelta(days=day)
            record_assets(self.path, {"daoju": day, "phone_points": None})
        self.time.return_value += timedelta(days=2)
        record_assets(self.path, {"daoju": 55})
        saved = read_overview(self.path)
        self.assertEqual(len(saved["days"]), 31)
        self.assertNotIn("phone_points", saved["assets"])
        self.assertEqual(changes(saved["days"][max(saved["days"])]), "暂无可确认变动")
