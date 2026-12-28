"""官方论坛界面测试，模拟可见页面，不读取任何真实登录信息。"""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import activity_forum as forum
from activity_http import ActivityError
from desktop_storage import read_json, write_json


class AccountPageTests(TestCase):
    def test_other_accounts_only_include_registered_siblings_in_order(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        first, second, third = "a" * 32, "b" * 32, "c" * 32
        accounts = root / "accounts"
        self.assertEqual(forum.other_account_dirs(root / "standalone"), [])
        write_json(root / "accounts.json", [{"id": third}, {"id": first}, {"id": second}])
        self.assertEqual(forum.other_account_dirs(accounts / first), [accounts / third, accounts / second])

    def test_missing_or_invalid_account_list_prevents_identity_checks(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        first = "a" * 32
        path = root / "accounts" / first
        with self.assertRaises(ActivityError):
            forum.other_account_dirs(path)
        for entries in ([], {}, [{}], [{"id": "b" * 32}], [{"id": first}, {"id": "../other"}],
                        [{"id": first}, {"id": first}], [{"id": first}, {"id": None}]):
            with self.subTest(entries=entries):
                write_json(root / "accounts.json", entries)
                with self.assertRaises(ActivityError):
                    forum.other_account_dirs(path)

    def test_account_page_is_blank_and_closed_without_opening_forum(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        browser = Mock()
        context = browser.chromium.launch_persistent_context.return_value
        context.pages = [Mock(url="https://example.org/")]
        api = SimpleNamespace(Error=RuntimeError, sync_playwright=lambda: nullcontext(browser))
        with patch.dict("sys.modules", {"playwright.sync_api": api}):
            with forum.account_browser_page(directory, visible=True) as page:
                self.assertIs(page, context.new_page.return_value)
                page.goto.assert_not_called()
        context.close.assert_called_once()
        launch = browser.chromium.launch_persistent_context.call_args
        self.assertEqual(launch.args[0], str(directory / "forum_browser"))
        self.assertFalse(launch.kwargs["headless"])


class ForumTests(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        write_json(self.directory / "session.json", {"uin": "123456"})
        self.page = Mock(url=forum.FORUM_URL)
        self.enterContext(patch("tkinter.Tk"))
        self.dialog = self.enterContext(patch("tkinter.messagebox", create=True))
        self.dialog.askokcancel.return_value = True
        self.dialog.askyesno.return_value = True
        self.browser = self.enterContext(patch.object(forum, "_forum_page", return_value=nullcontext(self.page)))
        self.author = Mock()
        self.author.count.return_value = 1
        self.author.inner_text.return_value = "论坛测试账户"
        self.login = Mock()
        self.login.count.return_value = 0
        self.identity_selector = Mock()
        self.state = Mock()
        self.state.inner_text.return_value = "您今天还没有签到"
        self.button = Mock()
        self.notice = Mock()
        self.notice.is_visible.return_value = False
        self.page.locator.side_effect = {
            f"{forum._AUTHOR}:visible, {forum._LOGIN}": self.identity_selector,
            "a.aclogin:visible": self.login,
            ".qdright .mainCon .user .author": self.author,
            ".qdleft .paiming .font": self.state,
            ".qdleft #JD_sign": self.button,
            "#messagetext": self.notice,
        }.__getitem__

    def bind(self, *, force=False):
        with patch.object(forum, "_confirm_login", return_value="论坛测试账户"):
            self.assertEqual(forum.login_forum(self.directory, force=force), 0)
        self.browser.assert_called_once_with(self.directory, visible=True)
        self.assertTrue(forum.forum_linked(self.directory))
        self.browser.reset_mock()

    def test_requires_explicit_confirmation(self):
        with self.assertRaises(ActivityError):
            forum.run_forum(self.directory, False)
        self.browser.assert_not_called()
        with patch.object(forum, "_confirm_login", side_effect=ActivityError("取消")), self.assertRaises(ActivityError):
            forum.login_forum(self.directory)
        self.assertFalse(forum.forum_linked(self.directory))

    def test_account_changes_invalidate_confirmation(self):
        self.bind()
        write_json(self.directory / "session.json", {"uin": "654321"})
        self.assertFalse(forum.forum_linked(self.directory))
        with self.assertRaises(ActivityError):
            forum.run_forum(self.directory, False)
        self.browser.assert_not_called()

    def test_login_reconfirms_returned_author(self):
        with patch.object(forum, "_confirm_login", return_value="别的账户"), self.assertRaises(ActivityError):
            forum.login_forum(self.directory)
        self.assertFalse(forum.forum_linked(self.directory))

    def test_visible_forum_name_only_asks_to_match_identity_once(self):
        self.assertEqual(forum.login_forum(self.directory), 0)
        self.dialog.askokcancel.assert_not_called()
        self.login.click.assert_not_called()
        self.dialog.askyesno.assert_called_once()
        prompt = self.dialog.askyesno.call_args.args[1]
        self.assertIn("论坛测试账户", prompt)
        self.assertIn("3456", prompt)
        self.assertNotIn("123456", prompt)
        self.page.goto.assert_called_once()
        self.assertEqual(forum.login_forum(self.directory), 0)
        self.dialog.askyesno.assert_called_once()
        self.dialog.askokcancel.assert_not_called()
        self.button.click.assert_not_called()

    def test_explicit_update_allows_switch_but_requires_confirmation(self):
        self.bind()
        self.author.inner_text.side_effect = ["论坛测试账户", "切换用户", "切换用户"]
        self.assertEqual(forum.login_forum(self.directory, force=True), 0)
        self.dialog.askokcancel.assert_called_once()
        self.assertIn("切换", self.dialog.askokcancel.call_args.args[1])
        self.assertIn("切换用户", self.dialog.askyesno.call_args.args[1])
        self.assertEqual(forum._confirmed_identity(self.directory)["author"], "切换用户")
        self.button.click.assert_not_called()

    def test_signed_out_opens_only_login_link_and_reloads_before_and_after_confirmation(self):
        self.author.inner_text.return_value = "  "
        self.login.count.return_value = 1

        def signed_in(*args, **kwargs):
            self.author.inner_text.return_value = "论坛测试账户"
            self.login.count.return_value = 0
            return True
        self.dialog.askokcancel.side_effect = signed_in
        self.assertEqual(forum.login_forum(self.directory), 0)
        self.login.click.assert_called_once_with()
        self.assertIn("头像", self.dialog.askokcancel.call_args.args[1])
        self.assertEqual(self.page.goto.call_count, 2)
        self.dialog.askyesno.assert_called_once()
        self.button.click.assert_not_called()

    def test_user_cancel_or_account_changed_during_confirmation_cannot_associate(self):
        self.dialog.askyesno.return_value = False
        with self.assertRaises(ActivityError):
            forum.login_forum(self.directory)
        def changed(*args, **kwargs):
            write_json(self.directory / "session.json", {"uin": "654321"})
            return True
        self.dialog.askyesno.side_effect = changed
        with self.assertRaisesRegex(ActivityError, "已切换"):
            forum.login_forum(self.directory)
        self.assertFalse((self.directory / "forum_identity.json").exists())

    def test_ambiguous_page_does_not_trigger_login_or_allow_sign(self):
        self.bind()
        for authors, links in ((0, 0), (2, 0), (0, 2), (1, 1)):
            with self.subTest(authors=authors, links=links):
                self.author.count.return_value = authors
                self.login.count.return_value = links
                with self.assertRaisesRegex(ActivityError, "暂无法核对"):
                    forum.run_forum(self.directory, False)
                with self.assertRaisesRegex(ActivityError, "暂无法核对"):
                    forum.login_forum(self.directory)
        self.page.url = "https://example.org/intermediate"
        with self.assertRaisesRegex(ActivityError, "请稍后重试"):
            forum.run_forum(self.directory, False)
        self.login.click.assert_not_called()
        self.button.click.assert_not_called()
        self.dialog.askokcancel.assert_not_called()

    def test_redirect_during_identity_check_stops_before_click(self):
        self.bind()
        self.identity_selector.first.wait_for.side_effect = lambda **kw: setattr(
            self.page, "url", "https://example.org/intermediate")
        with self.assertRaisesRegex(ActivityError, "请稍后重试"):
            forum.run_forum(self.directory, False)
        self.login.click.assert_not_called()
        self.button.click.assert_not_called()

    def test_only_explicit_login_entry_reports_login_expired(self):
        self.bind()
        self.author.is_visible.return_value = False
        self.login.count.return_value = 1
        with self.assertRaisesRegex(ActivityError, "论坛登录失效"):
            forum.run_forum(self.directory, False)
        self.login.click.assert_not_called()
        self.button.click.assert_not_called()

    def test_another_listed_accounts_forum_identity_cannot_be_associated_or_used(self):
        root = self.directory
        first, second = "a" * 32, "b" * 32
        self.directory = root / "accounts" / first
        other = root / "accounts" / second
        write_json(root / "accounts.json", [{"id": first}, {"id": second}])
        write_json(self.directory / "session.json", {"uin": "123456"})
        write_json(other / "session.json", {"uin": "654321"})
        original = {"uin": "654321", "author": "论坛测试账户"}
        write_json(other / "forum_identity.json", original)
        with self.assertRaisesRegex(ActivityError, "其他本机账户"):
            forum.login_forum(self.directory, force=True)
        self.dialog.askyesno.assert_not_called()
        self.assertFalse(forum.forum_linked(self.directory))
        write_json(self.directory / "forum_identity.json", {"uin": "123456", "author": original["author"]})
        self.browser.reset_mock()
        with self.assertRaisesRegex(ActivityError, "其他本机账户"):
            forum.run_forum(self.directory, False)
        self.browser.assert_not_called()
        self.button.click.assert_not_called()
        self.assertEqual(read_json(other / "forum_identity.json"), original)
        write_json(root / "accounts.json", [{"id": first}])
        self.assertEqual(forum.login_forum(self.directory), 0)

    def test_changed_author_immediately_before_signin_stops_without_click(self):
        self.bind()
        self.author.inner_text.side_effect = ["论坛测试账户", "其他用户"]
        with self.assertRaisesRegex(ActivityError, "身份已变化"):
            forum.run_forum(self.directory, False)
        self.button.click.assert_not_called()

    def test_new_conflict_during_confirmation_preserves_previous_record(self):
        root = self.directory
        first, second = "a" * 32, "b" * 32
        self.directory = root / "accounts" / first
        other = root / "accounts" / second
        write_json(root / "accounts.json", [{"id": first}, {"id": second}])
        write_json(self.directory / "session.json", {"uin": "123456"})
        previous = {"uin": "123456", "author": "原论坛用户"}
        write_json(self.directory / "forum_identity.json", previous)

        def confirm(*args, **kwargs):
            write_json(other / "forum_identity.json", {"uin": "654321", "author": "论坛测试账户"})
            return True

        self.dialog.askyesno.side_effect = confirm
        with self.assertRaisesRegex(ActivityError, "其他本机账户"):
            forum.login_forum(self.directory)
        self.assertEqual(forum._confirmed_identity(self.directory), previous)
        self.button.click.assert_not_called()

    def test_read_only_and_already_signed_never_submit(self):
        self.bind()
        forum.run_forum(self.directory, True)
        self.state.inner_text.return_value = "您今天已经签到"
        forum.run_forum(self.directory, False)
        self.button.click.assert_not_called()

    def test_expired_changed_and_ambiguous_login(self):
        self.bind()
        for name in ("", "其他账户"):
            self.author.inner_text.return_value = name
            with self.assertRaises(ActivityError):
                forum.run_forum(self.directory, False)
        self.author.inner_text.return_value = "论坛测试账户"
        self.state.inner_text.return_value = "无法访问"
        with self.assertRaises(ActivityError):
            forum.run_forum(self.directory, False)
        self.page.url = "https://example.org/"
        with self.assertRaises(ActivityError):
            forum.run_forum(self.directory, False)
        self.button.click.assert_not_called()

    def test_verified_signin(self):
        self.bind()
        self.state.inner_text.side_effect = ["您今天还没有签到", "您今日签到排名"]
        forum.run_forum(self.directory, False)
        self.button.click.assert_called_once_with()
        self.assertEqual(self.state.inner_text.call_count, 2)

    def test_no_repeat_after_unconfirmed_click(self):
        self.bind()
        with self.assertRaisesRegex(ActivityError, "未确认签到"):
            forum.run_forum(self.directory, False)
        self.button.click.assert_called_once_with()

    def test_group_restriction_before_redirect(self):
        self.bind()
        self.notice.is_visible.return_value = True
        self.notice.inner_text.return_value = "plugin_groupontallow"
        with self.assertRaisesRegex(ActivityError, "用户组"):
            forum.run_forum(self.directory, False)
        self.button.click.assert_called_once_with()

    def test_group_denial_pauses_until_next_day_or_new_confirmation(self):
        self.bind()
        self.notice.is_visible.return_value = True
        self.notice.inner_text.return_value = "plugin_groupontallow"
        with patch.object(forum, "beijing_stamp", return_value="2026-12-28 16:00:00") as now:
            for _ in range(2):
                with self.assertRaisesRegex(ActivityError, "用户组"):
                    forum.run_forum(self.directory, False)
            self.button.click.assert_called_once()
            self.state.inner_text.return_value = "您今天已经签到"
            forum.run_forum(self.directory, False)
            self.button.click.assert_called_once()
            self.state.inner_text.return_value = "您今天还没有签到"
            now.return_value = "2026-12-29 00:00:00"
            with self.assertRaisesRegex(ActivityError, "用户组"):
                forum.run_forum(self.directory, False)
            self.assertEqual(self.button.click.call_count, 2)
            self.browser.reset_mock()
            self.bind()
            with self.assertRaisesRegex(ActivityError, "用户组"):
                forum.run_forum(self.directory, False)
            self.assertEqual(self.button.click.call_count, 2)
            self.browser.reset_mock()
            self.bind(force=True)
            with self.assertRaisesRegex(ActivityError, "用户组"):
                forum.run_forum(self.directory, False)
            self.assertEqual(self.button.click.call_count, 3)
