"""隔离的授权流程回归。禁止打开真实登录窗口或访问网络。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from activity_config import default_config, load_config, save_config
from desktop_authorization import AUTH_ACTIONS, AuthorizationDialog, account_alerts, authorization_steps
from desktop_overview import record_assets
from desktop_storage import write_json


class AuthorizationTests(TestCase):
    def setUp(self):
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.enterContext(patch("desktop_authorization.tk.Toplevel"))
        self.enterContext(patch("desktop_authorization.tk.Menu"))
        self.enterContext(patch("desktop_authorization.ttk"))
        self.web = self.enterContext(patch("activity_web_login.show_web_login", return_value=None))
        self.credit = self.enterContext(patch("credit_diamond.authorize_credit"))
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.account = {"id": "a", "name": "甲"}
        session = {"uin": "123456", "userId": "1", "token": "offline"}
        write_json(self.path / "session.json", session)
        self.app = Mock(accounts=[self.account], current=None, queue=[], closing=False, updating=False,
                        account_snapshots={"a": (None, session, {}, "", None)})
        self.app.queries.cells = {}
        self.app.account_path.return_value = self.path
        self.app.is_busy.return_value = False
        self.app.enqueue.side_effect = lambda a, op: setattr(self.app, "current", (a, op))
        self.configure(["phone", "daoju", "forum"])
        self.dialog = AuthorizationDialog(self.app, self.account, Mock(), None)
        self.dialog.start_button = Mock()

    def configure(self, enabled, web=""):
        save_config(self.path, {**default_config(web), "enabled": enabled})

    def finish(self, action, success=True, **kwargs):
        self.app.current = None
        self.dialog.worker_done(self.account, action, success, **kwargs)

    def test_merges_helper_services_and_respects_skip(self):
        alerts = AUTH_ACTIONS.keys() - {"道聚城签到与兑换需授权"}
        self.assertEqual(authorization_steps(alerts), ["login", "daoju", "forum_login"])
        self.assertEqual(authorization_steps(alerts, {"login"}), ["daoju", "forum_login"])
        self.assertEqual(authorization_steps(["官网已失效", "官网未授权", "信用分需授权"]), ["website", "credit"])
        self.assertEqual(authorization_steps(["论坛用户组受限", "需绑定"]), [])

    def test_preexisting_and_disabled_services_never_prompt(self):
        self.configure(["phone", "daoju"], "uin=o123456; skey=offline")
        self.dialog.start()
        self.web.assert_not_called()
        self.app.enqueue.assert_not_called()
        self.credit.assert_not_called()
        self.assertIsNone(self.dialog.active)

    def test_rechecks_after_website_and_never_repeats_accepted_step(self):
        self.dialog.start()
        self.dialog.start()
        self.app.enqueue.assert_called_once_with(self.account, "website")
        self.configure(["phone", "daoju", "forum"], "uin=o123456; skey=offline")
        self.finish("website")
        self.web.assert_not_called()
        self.assertEqual(self.dialog.active, "forum_login")
        self.finish("forum_login")
        self.assertIsNone(self.dialog.active)
        self.assertEqual(self.app.enqueue.call_count, 2)

    def test_failed_login_stops_and_can_retry(self):
        self.dialog.start()
        self.finish("website", False)
        self.web.assert_not_called()
        self.assertIsNone(self.dialog.active)
        self.dialog.start()
        self.finish("website", False, skipped=True)
        self.web.assert_called_once()
        self.assertIsNone(self.dialog.active)
        self.assertEqual(self.app.enqueue.call_count, 2)

    def test_retry_only_reopens_cancelled_step_and_preserves_skips(self):
        self.dialog.start()
        self.finish("website", False, skipped=True)
        self.web.assert_called_once()
        self.assertIsNone(self.dialog.active)
        self.dialog.start_button.configure.assert_called_with(state="normal")
        self.web.return_value = SimpleNamespace(skipped=True)
        self.dialog.start()
        self.assertEqual(self.web.call_count, 2)
        self.assertEqual(self.dialog.active, "forum_login")
        self.finish("forum_login", False)
        self.dialog.start()
        self.assertEqual(self.dialog.active, "forum_login")
        self.finish("forum_login")
        self.dialog.refresh()
        self.dialog.start_button.configure.assert_called_with(state="disabled")
        self.dialog.start()
        self.assertIsNone(self.dialog.active)
        self.assertEqual(self.web.call_count, 2)
        self.assertEqual([call.args[1] for call in self.app.enqueue.call_args_list],
                         ["website", "forum_login", "forum_login"])
        self.dialog.start("website")
        self.assertEqual(self.dialog.active, "website")

    def test_helper_success_covers_website_and_credit_in_same_dialog_only(self):
        self.configure(["phone"])
        self.app.account_snapshots["a"][2]["auth_expired"] = True
        self.app.queries.cells[self.path, "credit"] = SimpleNamespace(pending=False, text="去授权")
        self.dialog.start()
        self.assertEqual(self.dialog.active, "login")
        self.app.account_snapshots["a"][2]["auth_expired"] = False
        self.finish("login")
        self.dialog.start()
        self.app.enqueue.assert_called_once_with(self.account, "login")
        self.credit.assert_not_called()
        self.assertIsNone(self.dialog.active)
        self.dialog.start("credit")
        self.credit.assert_called_once()
        self.credit.call_args.args[-1]("已跳过信用分授权。")
        other = AuthorizationDialog(self.app, self.account, Mock(), None)
        other.start()
        self.assertEqual(other.active, "website")

    def test_single_service_and_late_completion_cannot_advance(self):
        self.dialog.start("website")
        self.finish("website")
        self.web.assert_not_called()
        self.dialog.start("website")
        self.assertEqual(self.dialog.active, "website")
        self.dialog.window.winfo_exists.return_value = False
        self.finish("website")
        self.web.assert_not_called()

    def test_daoju_requires_same_account_and_rechecks_asset_error(self):
        self.configure(["daoju"], "uin=o654321; skey=offline")
        self.assertIn("道聚城需授权", account_alerts(self.app, self.account))
        self.configure(["daoju"], "uin=o123456; skey=offline")
        record_assets(self.path, {}, errors={"daoju": "未授权"})
        self.assertIn("道聚城需授权", account_alerts(self.app, self.account))
        self.web.side_effect = lambda parent, callback, **kw: callback("uin=o123456; skey=updated")
        self.dialog.start()
        self.web.assert_called_once()
        self.assertEqual(load_config(self.path)["web_cookie"], "uin=o123456; skey=offline")
        self.assertEqual(account_alerts(self.app, self.account), [])
        self.app.request_assets.assert_called_once_with(self.account)

    def enable_quick_balance(self, *, linked=False):
        self.configure(["daoju", "forum"])
        self.app.account_snapshots["a"][1]["nickname"] = "演示昵称"
        if linked:
            write_json(self.path / "forum_identity.json", {"uin": "123456", "author": "论坛昵称"})

    def test_quick_balance_waits_for_forum_and_skip_never_opens_daoju_qr(self):
        self.enable_quick_balance()
        self.dialog.start()
        self.app.enqueue.assert_called_once_with(self.account, "forum_login")
        self.enable_quick_balance(linked=True)
        self.finish("forum_login")
        self.assertEqual(self.dialog.active, "daoju_web")
        self.assertIn("头像", self.dialog.hint.configure.call_args.kwargs["text"])
        self.finish("daoju_web", False, skipped=True)
        self.dialog.start()
        self.assertEqual(self.app.enqueue.call_count, 2)
        self.web.assert_not_called()
        self.assertIn("道聚城签到与兑换", self.dialog.hint.configure.call_args.kwargs["text"])
        self.dialog.start("daoju")
        self.web.assert_called_once()

    def test_quick_balance_rechecks_forum_and_does_not_prompt_again_after_skip(self):
        self.enable_quick_balance()
        self.dialog.start()
        self.finish("forum_login", False, skipped=True)
        self.dialog.start()
        self.app.enqueue.assert_called_once_with(self.account, "forum_login")
        self.web.assert_not_called()

    def test_manually_refreshing_forum_forces_confirmation_and_matches_worker(self):
        self.enable_quick_balance(linked=True)
        self.dialog.start("forum_login")
        self.app.enqueue.assert_called_once_with(self.account, "forum_login:force")
        self.dialog.worker_done(self.account, "forum_login", True)
        self.assertIsNotNone(self.dialog.active)
        self.finish("forum_login:force")
        self.assertIsNone(self.dialog.active)
        self.dialog.start()
        self.assertEqual(self.dialog.active, "daoju_web")
        self.finish("daoju_web")
        self.dialog.start()
        self.assertEqual(self.app.enqueue.call_count, 2)
        self.web.assert_not_called()

    def test_manual_quick_balance_checks_current_requirements(self):
        self.enable_quick_balance()
        self.dialog.start("daoju_web")
        self.app.enqueue.assert_not_called()
        self.assertIn("论坛", self.dialog.hint.configure.call_args.kwargs["text"])
        self.enable_quick_balance(linked=True)
        self.configure(["forum"])
        self.dialog.start("daoju_web")
        self.app.enqueue.assert_not_called()
        self.assertIn("道聚城", self.dialog.hint.configure.call_args.kwargs["text"])
        self.configure(["daoju"])
        self.dialog.start("daoju_web")
        self.app.enqueue.assert_called_once_with(self.account, "daoju_web")

    def test_balance_only_reminder_never_auto_requests_spending_grant(self):
        alert = "道聚城签到与兑换需授权"
        self.assertIn(alert, AUTH_ACTIONS)
        self.assertEqual(authorization_steps(["道聚城需授权", alert]), [])
        self.enable_quick_balance(linked=True)
        with patch("desktop_authorization.account_alerts", return_value=[alert]):
            self.dialog.start()
            self.dialog.refresh()
            self.dialog.start_button.configure.assert_called_with(state="disabled")
            self.app.enqueue.assert_not_called()
            self.web.assert_not_called()
            self.assertIn("单独更新", self.dialog.hint.configure.call_args.kwargs["text"])
            self.assertIn("道聚城签到与兑换", self.dialog.hint.configure.call_args.kwargs["text"])
            self.dialog.start("daoju")
            self.web.assert_called_once()

    def test_generic_nickname_or_disabled_forum_preserves_daoju_qr(self):
        self.enable_quick_balance()
        self.app.account_snapshots["a"][1]["nickname"] = "道聚城用户"
        self.dialog.start()
        self.web.assert_called_once()
        self.configure(["daoju"])
        self.app.account_snapshots["a"][1]["nickname"] = "演示昵称"
        self.dialog.start()
        self.assertEqual(self.web.call_count, 2)
        self.app.enqueue.assert_not_called()

    def test_credit_skip_restores_previous_cell_and_does_not_restart(self):
        self.configure([])
        cell = SimpleNamespace(pending=False, text="去授权")
        self.app.queries.cells[self.path, "credit"] = cell
        self.dialog.start()
        self.assertTrue(cell.pending)
        self.assertEqual(self.dialog.active, "credit")
        self.credit.call_args.args[-1]("已跳过信用分授权。")
        self.assertFalse(cell.pending)
        self.assertEqual(cell.text, "去授权")
        self.app.queries.request.assert_not_called()
        self.dialog.start()
        self.credit.assert_called_once()
        self.dialog.start("credit")
        self.assertEqual(self.credit.call_count, 2)

    def test_credit_failure_can_retry_from_main_button(self):
        self.configure([])
        self.app.queries.cells[self.path, "credit"] = SimpleNamespace(pending=False, text="去授权")
        self.dialog.start()
        self.credit.call_args.args[-1]("信用分授权中断，请稍后重试。")
        self.dialog.start_button.configure.assert_called_with(state="normal")
        self.dialog.start()
        self.assertEqual(self.credit.call_count, 2)

    def test_custom_rule_only_requests_its_active_scopes(self):
        key = "custom_test01"
        self.configure([key])
        rule = {"name": "示例", "start": "", "end": "", "url": "", "steps": [
            {"kind": "ams", "serviceType": "djc"}, {"kind": "http", "enabled": False}]}
        with patch("activity_rules.load_rules", return_value={key: rule}):
            self.assertEqual(account_alerts(self.app, self.account), ["道聚城需授权"])
            rule["steps"][1]["enabled"] = True
            self.assertEqual(account_alerts(self.app, self.account), ["官网未授权", "道聚城需授权"])
            rule["end"] = "2000-01-01"
            self.assertEqual(account_alerts(self.app, self.account), [])
