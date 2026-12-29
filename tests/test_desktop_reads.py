"""用临时账户和模拟调度器验证后台只读查询，不启动窗口或工作进程。"""
from collections import deque
from datetime import datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from activity_config import default_config, save_config
from desktop_app import DesktopApp
from desktop_overview import read_overview, record_assets
from desktop_storage import read_json, write_json


class DesktopReadsTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(root)}))
        for path in ("desktop_app.launch_worker", "tkinter.Tk", "requests.Session.request", "urllib.request.urlopen"):
            self.enterContext(patch(path, side_effect=AssertionError("只允许本地模拟")))
        now = datetime(2026, 12, 28, 9, 30)
        self.enterContext(patch("activity_catalog.beijing_now", return_value=now))
        self.enterContext(patch("desktop_app.beijing_now", return_value=now))
        self.enterContext(patch("desktop_app.time.monotonic", return_value=120))
        app = self.app = DesktopApp.__new__(DesktopApp)
        app.directory = root
        app.root = Mock()
        app.root.grab_current.return_value = None
        app.queue, app.background_reads = deque(), {}
        app.current = app.process = app.launch_future = app.adding_account = app.authorization = None
        app.updating = app.closing = app.cancelled = False
        app.tree, app.log, app.refresh, app.set_all_checked = Mock(), Mock(), Mock(), Mock()
        app.queries, app.notice, app.worker_launcher = Mock(), Mock(), Mock()
        app.queries.poll.return_value = False
        app.last_notice = 120
        app.statuses, app.details_requested_at, app.schedule_retry_after = {}, {}, {}
        app.accounts, app.account_snapshots = [], {}
        self.first, self.second = self.account("a"), self.account("b")

    def account(self, uid):
        account = {"id": uid, "name": uid, "enabled": False, "time": "00:00"}
        self.app.accounts.append(account)
        session = {"uin": uid, "userId": uid, "token": "offline"}
        write_json(self.app.account_path(account) / "session.json", session)
        self.app.account_snapshots[uid] = (None, session, {}, "已验证", {})
        return account

    def test_startup_only_plans_missing_data_for_valid_accounts(self):
        app = self.app
        app.account_snapshots["b"][4].update(month="2026-12", user_id="b", paired=False)
        record_assets(app.account_path(self.second), {"diamond": "未开通", "fragments": 0})
        self.account("c")
        app.account_snapshots["c"][2]["auth_expired"] = True
        self.account("d")
        app.account_snapshots["d"][1].pop("token")
        app.plan_startup_reads()
        app.plan_startup_reads()
        self.assertEqual(app.background_reads, {("a", "details"): "details", ("a", "assets"): "assets:stale"})
        self.assertFalse(app.queue)
        app.worker_launcher.submit.assert_not_called()

    def test_corrupt_snapshot_does_not_block_other_accounts(self):
        app = self.app
        write_json(app.account_path(self.first) / "overview.json", ["private"])
        app.plan_startup_reads()
        self.assertNotIn(("a", "assets"), app.background_reads)
        self.assertIn(("b", "assets"), app.background_reads)
        self.assertNotIn("private", str(app.log.call_args_list))

    def test_login_request_replaces_stale_and_takes_priority_over_startup(self):
        app = self.app
        app.plan_startup_reads()
        app.request_assets(self.second)
        app.request_assets(self.second)
        app.start_background_read()
        app.start_background_read()
        self.assertEqual(list(app.queue), [(self.second, "assets:login")])
        self.assertNotIn(("b", "assets"), app.background_reads)
        self.assertIn(("b", "details"), app.background_reads)
        app.queue.clear()
        app.start_background_read()
        self.assertEqual(list(app.queue), [(self.first, "details")])
        self.assertEqual(app.details_requested_at, {"a": 120})

    def test_paused_reads_survive_modal_window_update_close_and_busy_queue(self):
        app = self.app
        app.request_assets(self.first)
        app.root.grab_current.return_value = object()
        app.start_background_read()
        app.root.grab_current.return_value = None
        for attr, value in (("current", (self.second, "run")), ("updating", True), ("closing", True)):
            with patch.object(app, attr, value):
                app.start_background_read()
        self.assertFalse(app.queue)
        app.enqueue(self.second, "run")
        app.start_background_read()
        self.assertEqual(list(app.queue), [(self.second, "run")])
        self.assertEqual(app.background_reads, {("a", "assets"): "assets:login"})

    def test_start_rechecks_deleted_and_expired_accounts(self):
        app = self.app
        app.request_assets(self.first)
        app.request_assets(self.second)
        app.accounts.remove(self.first)
        del app.account_snapshots["a"]
        app.account_snapshots["b"][2]["auth_expired"] = True
        app.start_background_read()
        app.start_background_read()
        self.assertFalse(app.queue)
        self.assertFalse(app.background_reads)

    def test_login_retains_results_and_clears_only_renewed_authorizations(self):
        app = self.app
        path = app.account_path(self.first)
        save_config(path, {**default_config(), "daoju_cookie": "uin=o123456; skey=offline"})
        record_assets(path, {"fragments": 0}, errors={
            "diamond": "未授权", "daoju": "未授权", "phone_points": "未授权", "xinyue_coins": "需绑定"})
        app.account_snapshots["a"][2].update(auth_expired=True, history=[{"pending": 1}])
        write_json(path / "result.json", app.account_snapshots["a"][2])
        app.after_login(self.first)
        app.tree.selection_set.assert_called_once_with("a")
        app.set_all_checked.assert_called_once_with(False)
        self.assertEqual(read_json(path / "result.json"), {"history": [{"pending": 1}]})
        self.assertEqual(read_overview(path)["errors"], {"daoju": "未授权", "xinyue_coins": "需绑定"})
        self.assertEqual(app.background_reads, {("a", "assets"): "assets:login", ("a", "details"): "details"})
        self.assertFalse(app.queue)

    def test_website_only_login_keeps_assistant_state_without_details(self):
        app = self.app
        path = app.account_path(self.first)
        record_assets(path, {}, errors={"daoju": "未授权", "fragments": "未授权", "xinyue_coins": "未授权"})
        app.after_login(self.first, website_only=True)
        self.assertEqual(app.background_reads, {("a", "assets"): "assets:login"})
        self.assertEqual(read_overview(path)["errors"], {"fragments": "未授权"})

    def test_manual_refresh_replaces_pending_read_only_work_and_suppresses_repeats(self):
        app = self.app
        app.plan_startup_reads()
        app.enqueue(self.first, "details")
        app.enqueue(self.first, "assets")
        app.enqueue(self.first, "assets")
        self.assertEqual(list(app.queue), [(self.first, "assets")])
        self.assertEqual(app.background_reads, {("b", "details"): "details", ("b", "assets"): "assets:stale"})
        app.start_next()
        app.enqueue(self.first, "assets")
        self.assertFalse(app.queue)
        self.assertTrue(app.assets_refreshing("a"))
        self.assertFalse(app.assets_refreshing("b"))
        app.worker_launcher.submit.assert_called_once()

    def test_start_is_interactive_per_account_and_never_counts_as_a_claim(self):
        app = self.app
        app.read_output, app.notice_text = Mock(), Mock()
        app.enqueue(self.second, "start_tasks")
        app.enqueue(self.second, "start_tasks")
        self.assertEqual(list(app.queue), [(self.second, "start_tasks")])
        app.start_next()
        app.launch_future.done.return_value = True
        app.poll_worker_launch()
        self.assertIn("START", app.statuses["b"])
        app.process.poll.return_value = 5
        app.tick()
        self.assertIn("START 维护中", app.statuses["b"])
        self.assertNotIn("last_scheduled", self.second)
        self.assertNotIn("last_recovery", self.second)
        self.assertFalse((app.account_path(self.second) / "result.json").exists())

    def test_stone_shop_uses_clicked_account_and_queues_once_after_passive_read(self):
        app = self.app
        app.checked_accounts = {"a"}
        app.current = (self.second, "details")
        for _ in range(2):
            app.run_account_menu_action("b", "rewards:jianbao26")
        self.assertEqual(list(app.queue), [(self.second, "rewards:jianbao26")])
        self.assertEqual(app.checked_accounts, {"a"})
        self.assertIn("打开灵石兑换", app.log.call_args_list[0].args[0])
        app.current = None
        app.start_next()
        app.worker_launcher.submit.assert_called_once()
        self.assertEqual(app.worker_launcher.submit.call_args.args[1:],
                         (app.account_path(self.second), "rewards:jianbao26"))

    def test_like_guide_resumes_single_account_even_with_another_checked(self):
        app = self.app
        app.checked_accounts = {"a"}
        with patch("desktop_jianbao_share.show_like_steps") as show:
            app.run_account_menu_action("b", "like")
            self.assertFalse(app.queue)
            self.assertEqual(show.call_args.args[1]["uin"], "b")
            resume = show.call_args.args[-1]
            resume()
            resume()
            self.assertEqual(list(app.queue), [(self.second, "run:jianbao26:collect")])
            self.assertEqual(app.checked_accounts, {"a"})
            app.run_account_menu_action("b", "like")
            show.assert_called_once()

    def test_single_jianbao_shows_pending_interactions_only_after_success(self):
        app = self.app
        app.read_output, app.notice_text = Mock(), Mock()
        path = app.account_path(self.second) / "result.json"
        single, collect = "run:jianbao26", "run:jianbao26:collect"
        for action, code, cancelled, progress, expected in (
            (single, 0, False, "待点赞、待分享", "待点赞、待分享"),
            (single, 0, False, "待点赞", "待点赞"),
            (collect, 0, False, "待分享", "待分享"),
            (collect, 0, False, "执行完成", "完成"),
            ("run", 0, False, "待点赞", "完成"),
            (single, 1, False, "待分享", "有待处理项目，请查看日志"),
            (collect, 2, False, "待点赞", "失败，请查看日志或重新登录"),
            (single, 0, True, "待点赞", "已停止，部分任务可能已完成"),
        ):
            with self.subTest(action=action, code=code, cancelled=cancelled, progress=progress):
                write_json(path, {"activities": [{"id": "jianbao26", "status": progress}]})
                app.current = self.second, action
                app.cancelled = cancelled
                app.process = Mock()
                app.process.poll.return_value = code
                app.tick()
                self.assertEqual(app.statuses["b"].split(" ", 1)[1], expected)
                app.log.assert_called_with(f"b：{expected}")

    def test_jianbao_result_cannot_replace_expired_login_or_another_activity(self):
        app = self.app
        app.read_output, app.notice_text = Mock(), Mock()
        for code, result, expected in (
            (1, {"auth_expired": True, "activities": [{"id": "jianbao26", "status": "待分享"}]}, "登录已过期，请扫码更新"),
            (0, {"activities": [{"id": "phone", "status": "待领取"}]}, "完成"),
            (0, {"activities": []}, "完成"),
        ):
            with self.subTest(result=result):
                write_json(app.account_path(self.second) / "result.json", result)
                app.current = self.second, "run:jianbao26"
                app.process = Mock()
                app.process.poll.return_value = code
                app.tick()
                app.log.assert_called_with(f"b：{expected}")

    def test_account_menu_offers_only_current_unclaimed_like_task(self):
        from activity_jianbao import KEY, LIKE_TASK
        result = {"jianbao_day": "2026-12-28", "jianbao_interactions": {LIKE_TASK: 0}}
        self.app.account_snapshots["b"][2].update(result)
        self.app.tree.set.return_value = "—"
        for status in (0, 1, 2):
            result["jianbao_interactions"][LIKE_TASK] = status
            with self.subTest(status=status), patch("desktop_app.tk.Menu") as menu:
                top = Mock()
                menu.side_effect = [top, Mock()]
                self.app.open_account_menu("b", 0, 0)
                actions = {call.kwargs["label"]: call.kwargs["command"] for call in top.add_command.call_args_list}
                self.assertEqual("鉴宝点赞…" in actions, status == 0)
                if status == 0:
                    with patch.object(self.app, "run_account_menu_action") as start:
                        actions["鉴宝点赞…"]()
                        start.assert_called_once_with("b", "like")

    def test_quick_balance_blocks_duplicate_query_and_only_marks_daoju_busy(self):
        app = self.app
        app.enqueue(self.first, "daoju_web")
        app.start_next()
        self.assertEqual(app.refreshing_groups("a"), {"daoju"})
        self.assertFalse(app.refreshing_groups("b"))
        app.enqueue(self.first, "assets")
        self.assertFalse(app.queue)
        app.worker_launcher.submit.assert_called_once()

    def test_running_background_assets_accept_one_manual_task_without_duplicate_query(self):
        app = self.app
        for operation in ("assets:stale", "assets:login"):
            with self.subTest(operation=operation):
                app.current = (self.first, operation)
                app.enqueue(self.first, "assets")
                self.assertFalse(app.queue)
                app.enqueue(self.first, "run:phone")
                app.enqueue(self.first, "run:phone")
                self.assertEqual(list(app.queue), [(self.first, "run:phone")])
                app.queue.clear()

    def test_rejected_manual_refresh_keeps_pending_background_request(self):
        app = self.app
        app.request_assets(self.first)
        app.current = (self.first, "run")
        app.enqueue(self.first, "assets")
        self.assertFalse(app.queue)
        self.assertEqual(app.background_reads.get(("a", "assets")), "assets:login")
        app.current = None
        app.start_background_read()
        self.assertEqual(list(app.queue), [(self.first, "assets:login")])

    def test_scheduled_execution_starts_before_pending_assets(self):
        app = self.app
        app.request_assets(self.first)
        self.second["enabled"] = True
        app.tick()
        self.assertEqual(app.current, (self.second, "run"))
        self.assertIn(("a", "assets"), app.background_reads)
        app.worker_launcher.submit.assert_called_once()

    def test_stop_cancels_pending_and_running_reads_without_changing_daily_schedule(self):
        app = self.app
        app.plan_startup_reads()
        app.current = self.first, "assets:stale"
        app.process = Mock()
        app.process.poll.return_value = None
        app.enqueue(self.second, "assets")
        app.stop()
        self.assertTrue(app.cancelled)
        self.assertFalse(app.queue)
        self.assertFalse(app.background_reads)
        app.process.terminate.assert_called_once()
        self.assertNotIn("last_scheduled", self.first)
        self.assertNotIn("last_recovery", self.second)

    def test_stop_during_worker_start_prevents_same_day_reschedule(self):
        app = self.app
        self.first["enabled"] = True
        app.tick()
        self.assertEqual(app.current, (self.first, "run"))
        self.assertIsNone(app.process)
        app.stop()
        process = Mock()
        app.launch_future.done.return_value = True
        app.launch_future.result.return_value = process
        app.poll_worker_launch()
        process.terminate.assert_called_once()
        app.process = app.current = None
        app.tick()
        self.assertIsNone(app.current)
        self.assertFalse(app.queue)
        app.worker_launcher.submit.assert_called_once()
