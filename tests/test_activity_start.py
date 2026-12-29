"""START 任务导航。用模拟页面确认维护、跳转、关窗和超时，不联网。"""
from contextlib import nullcontext, redirect_stdout
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import activity_start as start
from activity_catalog import PORTALS
from activity_http import ActivityError
from desktop_worker import run_worker


class StartTests(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.log = StringIO()
        self.enterContext(redirect_stdout(self.log))
        api = SimpleNamespace(Error=RuntimeError, TimeoutError=TimeoutError)
        self.enterContext(patch.dict("sys.modules", {"playwright.sync_api": api}))
        self.page = Mock(spec_set=["goto", "url", "locator", "wait_for_event", "is_closed"])
        self.page.url = PORTALS["start"][2]
        self.page.is_closed.return_value = False
        self.browser = self.enterContext(patch.object(start, "account_browser_page",
                                                       return_value=nullcontext(self.page)))
        self.notice, self.tab, self.tasks = Mock(), Mock(), Mock()
        self.notice.all.return_value = []
        self.tab.count.return_value = 1
        self.tasks.count.return_value = 7
        self.page.locator.side_effect = {
            f"{start._BANNER}, {start._TAB}": Mock(), start._BANNER: self.notice,
            start._TAB: self.tab, start._TASKS: self.tasks,
        }.__getitem__

    def test_visible_maintenance_notice_wins_even_with_task_markup(self):
        self.enterContext(patch.object(start, "monotonic", return_value=1))
        for url in start._NOTICES:
            image = Mock()
            image.evaluate.return_value = url
            self.notice.all.return_value = [image]
            self.assertEqual(start.show_start_tasks(self.directory), 5)
            image.scroll_into_view_if_needed.assert_called_once()
            self.page.wait_for_event.assert_called_with("close", timeout=30000)
        self.tab.click.assert_not_called()
        self.tasks.count.assert_not_called()
        self.assertIn("维护中", self.log.getvalue())

    def test_click_task_nav_only_and_leave_account_check_to_user(self):
        self.tasks.count.side_effect = [0, 7]
        self.assertEqual(start.show_start_tasks(self.directory), 0)
        self.browser.assert_called_once_with(self.directory, visible=True)
        self.page.goto.assert_called_once_with(PORTALS["start"][2], wait_until="domcontentloaded", timeout=30000)
        self.tab.click.assert_called_once_with()
        self.tasks.first.scroll_into_view_if_needed.assert_called_once()
        self.tasks.first.click.assert_not_called()
        self.tasks.click.assert_not_called()
        self.page.wait_for_event.assert_called_once()
        self.assertIn("核对 QQ", self.log.getvalue())
        self.assertIn("不代表实际余额", self.log.getvalue())
        self.assertIn("勿误开通会员", self.log.getvalue())
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_active_task_tab_stays_open_and_warns_before_timeout(self):
        self.enterContext(patch.object(start, "monotonic", side_effect=[0, 4, 480]))
        self.page.wait_for_event.side_effect = TimeoutError
        self.assertEqual(start.show_start_tasks(self.directory), 0)
        self.tab.click.assert_not_called()
        self.assertEqual(self.page.wait_for_event.call_args_list, [
            call("close", timeout=476000), call("close", timeout=60000)])
        self.assertIn("1 分钟内关闭", self.log.getvalue())

    def test_worker_keeps_previous_run_and_uses_a_separate_log(self):
        self.enterContext(patch.dict(os.environ))
        (self.directory / "current.log").write_text("old", encoding="utf-8")
        with patch.object(start, "show_start_tasks", return_value=5) as show:
            self.assertEqual(run_worker(self.directory, "start_tasks"), 5)
        show.assert_called_once_with(self.directory.resolve())
        self.assertEqual((self.directory / "current.log").read_text(encoding="utf-8"), "old")
        self.assertFalse((self.directory / "result.json").exists())
        self.assertTrue((self.directory / "start-tasks.log").exists())

    def test_unavailable_or_redirected_portal_cannot_trigger_actions(self):
        with patch.object(start, "available_portals", return_value={}), self.assertRaises(ActivityError):
            start.show_start_tasks(self.directory)
        self.browser.assert_not_called()
        for url in ("https://example.org/", self.page.url.replace("act_id=320", "act_id=158")):
            self.page.url = url
            with self.assertRaises(ActivityError):
                start.show_start_tasks(self.directory)
        self.page.locator.assert_not_called()

    def test_unrecognized_banner_ambiguous_tab_or_changed_tasks(self):
        image = Mock()
        image.evaluate.return_value = "https://start.gtimg.com/act/img/unknown.png"
        self.notice.all.return_value = [image]
        for count in (0, 2):
            self.tab.count.return_value = count
            with self.assertRaisesRegex(ActivityError, "任务入口"):
                start.show_start_tasks(self.directory)
        self.tab.count.return_value = 1
        self.tasks.count.return_value = 8
        with self.assertRaisesRegex(ActivityError, "任务已变化"):
            start.show_start_tasks(self.directory)
        self.tab.click.assert_not_called()
        self.assertNotIn("维护中", self.log.getvalue())

    def test_navigation_during_loading_stops_before_click(self):
        def redirect():
            self.page.url = "https://example.org/"
            return 0

        self.tasks.count.side_effect = redirect
        with self.assertRaises(ActivityError):
            start.show_start_tasks(self.directory)
        self.tab.click.assert_not_called()

    def test_closed_during_load_is_a_skip_and_browser_failure_is_propagated(self):
        self.page.goto.side_effect = RuntimeError()
        self.page.is_closed.return_value = True
        self.assertEqual(start.show_start_tasks(self.directory), 4)
        self.page.is_closed.return_value = False
        with self.assertRaises(RuntimeError):
            start.show_start_tasks(self.directory)
        self.tab.click.assert_not_called()
