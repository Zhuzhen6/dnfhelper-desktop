"""本机活动分享面板使用模拟控件，不操作系统剪贴板或网络。"""
import tkinter as tk
from base64 import b64decode
from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch

from activity_catalog import ACTIVITIES
from activity_jianbao import KEY, LIKE_TASK, SHARE_TASK, _open_weekly_share
from desktop_jianbao_share import (ASSISTANT_PAGE, JianbaoShare, activity_qr, needs_like,
                                   show_like_steps, show_worker_share)


class SharePanelTests(TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 29)))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("不允许网络请求")))
        self.parent = Mock()
        self.parent.grab_current.return_value = None
        self.parent.state.return_value = "normal"
        self.panel = JianbaoShare(self.parent)
        self.panel.window = self.win = Mock()
        self.win.grab_current.return_value = None
        self.panel.identity, self.panel.link, self.panel.feedback = Mock(), Mock(), Mock()
        self.tk = self.enterContext(patch("desktop_jianbao_share.tk.Tk", return_value=self.parent))
        self.enterContext(patch("desktop_jianbao_share.apply_theme"))
        self.enterContext(patch("desktop_jianbao_share.JianbaoShare", return_value=self.panel))

    def test_public_qr_and_copy_use_only_the_catalog_url(self):
        import segno
        url = ACTIVITIES[KEY][2]
        with patch("segno.make_qr", wraps=segno.make_qr) as encoder:
            self.assertTrue(b64decode(activity_qr(), validate=True).startswith(b"\x89PNG\r\n\x1a\n"))
        encoder.assert_called_once_with(url, error="m")
        self.assertTrue(self.panel.show("0001"))
        self.win.clipboard_clear.assert_not_called()
        self.win.clipboard_append.assert_not_called()
        self.panel.copy()
        self.win.clipboard_clear.assert_called_once_with()
        self.win.clipboard_append.assert_called_once_with(url)
        self.assertIn("已复制", self.panel.feedback.configure.call_args.kwargs["text"])
        self.win.clipboard_append.side_effect = tk.TclError()
        self.panel.copy()
        self.assertIn("复制失败", self.panel.feedback.configure.call_args.kwargs["text"])

    def test_like_only_offered_for_today_and_enabled_task(self):
        result = {"jianbao_day": "2026-12-29", "jianbao_interactions": {LIKE_TASK: 0}}
        self.assertTrue(needs_like(result))
        for status in (1, 2, 3, 9, None):
            self.assertFalse(needs_like({**result, "jianbao_interactions": {LIKE_TASK: status}}))
        self.assertFalse(needs_like({}))
        with patch("desktop_jianbao_share.tk.Toplevel") as dialog:
            show_like_steps(self.parent, {"uin": "123456"}, result, {"enabled": []}, Mock())
            self.clock.return_value = datetime(2026, 12, 30)
            self.assertFalse(needs_like(result))
            show_like_steps(self.parent, {"uin": "123456"}, result, {"enabled": [KEY]}, Mock())
            dialog.assert_not_called()

    def test_like_guide_never_opens_official_app_or_claims_without_click(self):
        result = {"jianbao_day": "2026-12-29", "jianbao_interactions": {LIKE_TASK: 0}}
        for installed in (True, False):
            with self.subTest(installed=installed), patch("desktop_jianbao_share.tk.Toplevel") as dialog, \
                    patch("desktop_jianbao_share.ttk") as widgets, patch("subprocess.Popen") as launch, \
                    patch("desktop_jianbao_share.sys.platform", "darwin"), patch("webbrowser.open") as browse, \
                    patch("desktop_jianbao_share.MAC_ASSISTANT") as app:
                app.is_dir.return_value = installed
                resume = Mock()
                show_like_steps(self.parent, {"uin": "123456"}, result,
                                {"enabled": [KEY], "jianbao_draw": installed}, resume)
                buttons = {c.kwargs["text"]: c.kwargs["command"] for c in widgets.Button.call_args_list}
                self.assertIn("尾号 3456", str(widgets.Label.call_args_list))
                self.assertNotIn("123456", str(widgets.Label.call_args_list))
                self.assertIn("明渊鉴宝", str(widgets.Label.call_args_list))
                self.assertIn("不会再点赞或分享", str(widgets.Label.call_args_list))
                browse.assert_not_called()
                launch.assert_not_called()
                if installed:
                    buttons["打开官方助手"]()
                    launch.assert_called_once_with(["/usr/bin/open", str(app)])
                    browse.assert_not_called()
                else:
                    buttons["打开应用宝页面"]()
                    browse.assert_called_once_with(ASSISTANT_PAGE)
                    launch.assert_not_called()
                resume.assert_not_called()
                buttons["已点赞，领帖并抽奖" if installed else "已点赞，领帖"]()
                resume.assert_called_once_with()
                dialog.return_value.destroy.assert_called_once()

    def test_reuse_window_and_restart_close_timer(self):
        self.parent.state.return_value = "withdrawn"
        self.win.after.side_effect = ["first", "second"]
        self.assertTrue(self.panel.show("0001"))
        self.win.after.assert_called_once_with(8_000, self.panel.close)
        self.assertTrue(self.panel.show("0002"))
        self.win.after_cancel.assert_called_once_with("first")
        self.panel.identity.configure.assert_called_with(text="QQ 尾号 0002")
        self.win.after.call_args.args[1]()
        self.win.after_cancel.assert_called_with("second")
        self.assertIsNone(self.panel.window)
        self.panel.close()
        self.win.destroy.assert_called_once()

    def open_weekly_share(self, client):
        row = dict(status=0, type="share", keys="share", refreshCycle="week", conditionVal=1)
        progress = {"taskList": {SHARE_TASK: row}}
        client.params = {"uin": "100001"}
        client.info.return_value = {"taskList": {SHARE_TASK: {"status": 1}}}
        return _open_weekly_share(client, progress, show_worker_share)

    def test_worker_never_reports_when_link_is_hidden(self):
        client = Mock()
        self.panel.link.winfo_viewable.return_value = False
        self.assertEqual(self.open_weekly_share(client)["taskList"][SHARE_TASK]["status"], 0)
        client.call.assert_not_called()
        client.info.assert_not_called()
        self.parent.wait_window.assert_not_called()
        self.win.after.assert_not_called()
        self.win.destroy.assert_called_once()
        self.parent.destroy.assert_called_once()

    def test_worker_waits_for_one_eight_second_timer_before_reporting(self):
        client = Mock()

        def wait_for_close(window):
            self.assertIs(window, self.win)
            client.call.assert_not_called()
            self.win.after.assert_called_once_with(8_000, self.panel.close)
            self.panel.feedback.configure.assert_called_once()
            self.assertIn("8 秒", self.panel.feedback.configure.call_args.kwargs["text"])
            self.win.after.call_args.args[1]()
            self.panel.close()

        self.parent.wait_window.side_effect = wait_for_close
        self.assertIs(self.open_weekly_share(client), client.info.return_value)
        client.call.assert_called_once_with("taskComplete", taskId=SHARE_TASK)
        client.info.assert_called_once_with()
        self.parent.wait_window.assert_called_once_with(self.win)
        self.win.destroy.assert_called_once()
        self.parent.destroy.assert_called_once()

    def test_worker_skips_when_tk_cannot_start(self):
        self.tk.side_effect = tk.TclError()
        self.assertFalse(show_worker_share("0001"))
        self.parent.wait_window.assert_not_called()
        self.parent.destroy.assert_not_called()

    def test_worker_skips_when_window_cannot_display(self):
        self.win.deiconify.side_effect = tk.TclError()
        self.assertFalse(show_worker_share("0001"))
        self.parent.wait_window.assert_not_called()
        self.win.after.assert_not_called()
        self.win.destroy.assert_called_once()
        self.parent.destroy.assert_called_once()

    def test_worker_shutdown_during_wait_is_not_a_success(self):
        self.parent.wait_window.side_effect = tk.TclError()
        self.parent.destroy.side_effect = tk.TclError()
        self.assertFalse(show_worker_share("0001"))
        self.parent.destroy.assert_called_once()

    def test_skip_invalid_accounts_modals_minimized_and_closed_activity(self):
        for suffix in ("123456789", "123", "", None, "abcd"):
            self.assertFalse(self.panel.show(suffix))
        self.parent.grab_current.return_value = object()
        self.assertFalse(self.panel.show("0001"))
        self.parent.grab_current.return_value = None
        self.parent.state.return_value = "iconic"
        self.assertFalse(self.panel.show("0001"))
        self.parent.state.return_value = "normal"
        self.clock.return_value = datetime(2027, 1, 25)
        self.assertFalse(self.panel.show("0001"))
        self.win.deiconify.assert_not_called()

    def test_unmapped_window_hidden_link_or_new_modal_cannot_signal_success(self):
        for method, value in ((self.win.winfo_ismapped, False), (self.panel.link.winfo_viewable, False),
                              (self.win.grab_current, object())):
            with self.subTest(method=method):
                self.panel.window = self.win
                method.side_effect = [value]
                self.assertFalse(self.panel.show("0001"))
                method.side_effect = None
                self.assertIsNone(self.panel.window)
        self.win.after.assert_not_called()

    def test_display_error_during_parent_shutdown_is_not_a_success(self):
        self.win.deiconify.side_effect = tk.TclError()
        self.win.winfo_exists.side_effect = [True, tk.TclError()]
        self.assertFalse(self.panel.show("0001"))
        self.assertIsNone(self.panel.window)
