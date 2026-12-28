"""网页聚豆查询只使用模拟页面和临时账号。"""
from contextlib import nullcontext, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from activity_daoju_web import COIN_URL, DaojuLoginRequired, web_balance
from activity_http import ActivityError
from desktop_storage import write_json


class BrowserError(Exception):
    pass


class BrowserTimeout(BrowserError):
    pass


class DaojuWebTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "accounts" / ("a" * 32)
        self.other = root / "accounts" / ("b" * 32)
        write_json(root / "accounts.json", [{"id": self.path.name}, {"id": self.other.name}])
        self.session = {"uin": "123456", "nickname": "甲的昵称"}
        write_json(self.path / "session.json", self.session)
        write_json(self.path / "forum_identity.json", {"uin": "123456", "author": "论坛甲"})
        write_json(self.other / "session.json", {"uin": "654321", "nickname": "乙的昵称"})
        (self.path / "forum_browser").mkdir()

        api = SimpleNamespace(Error=BrowserError, TimeoutError=BrowserTimeout)
        self.enterContext(patch.dict("sys.modules", {"playwright.sync_api": api}))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.log = StringIO()
        self.enterContext(redirect_stdout(self.log))
        self.page = Mock(spec_set=["url", "goto", "locator", "get_by_text", "is_closed"])
        self.page.url = COIN_URL
        self.page.is_closed.return_value = False
        self.browser = self.enterContext(patch("activity_daoju_web.account_browser_page",
                                               return_value=nullcontext(self.page)))
        self.name = Mock(spec_set=["count", "inner_text"])
        self.coin = Mock(spec_set=["count", "inner_text", "filter"])
        self.name.count.return_value = self.coin.count.return_value = 1
        self.name.inner_text.return_value = "甲的昵称"
        self.coin.inner_text.return_value = " 23 "
        self.page.locator.side_effect = {"#login_qq_span_index:visible": self.name,
                                         "#my_coin:visible": self.coin}.__getitem__
        self.wait = self.coin.filter.return_value.first.wait_for
        self.exit_link = self.page.get_by_text.return_value.first
        self.exit_link.is_visible.return_value = True

    def test_zero_balance_is_valid_and_never_triggers_login_or_clicks(self):
        self.coin.inner_text.return_value = " 0\n"
        value = web_balance(self.path)
        self.assertIs(type(value), int)
        self.assertEqual(value, 0)
        self.browser.assert_called_once_with(self.path, visible=False)
        self.page.get_by_text.assert_called_with("退出", exact=True)
        self.exit_link.click.assert_not_called()
        self.assertFalse((self.path / "overview.json").exists())

    def test_visible_query_reports_only_qq_suffix(self):
        self.assertEqual(web_balance(self.path, visible=True), 23)
        self.browser.assert_called_once_with(self.path, visible=True)
        self.assertIn("3456", self.log.getvalue())
        self.assertNotIn("123456", self.log.getvalue())
        self.assertNotIn("甲的昵称", self.log.getvalue())

    def test_unknown_and_ambiguous_values_are_not_zero(self):
        for text in ("", "   ", "--", "-1", "2.0", "12 聚豆", "1 2", "9999999999"):
            with self.subTest(text=text), self.assertRaises(ActivityError):
                self.coin.inner_text.return_value = text
                web_balance(self.path)
        self.coin.inner_text.return_value = "23"
        for field in (self.name, self.coin):
            for count in (0, 2):
                field.count.return_value = count
                with self.assertRaises(ActivityError):
                    web_balance(self.path)
            field.count.return_value = 1

    def test_wrong_origin_path_or_redirect_during_read_rejected(self):
        for url in ("https://example.org/mall/coin.shtml", "https://daoju.qq.com/mall/other.shtml"):
            self.page.url = url
            with self.assertRaises(ActivityError):
                web_balance(self.path)
        self.page.locator.assert_not_called()
        self.page.url = COIN_URL

        def redirect():
            self.page.url = "https://example.org/"
            return "23"

        self.coin.inner_text.side_effect = redirect
        with self.assertRaises(ActivityError):
            web_balance(self.path)

    def test_mismatched_or_changed_page_nickname_rejected(self):
        self.name.inner_text.return_value = "乙的昵称"
        with self.assertRaises(ActivityError):
            web_balance(self.path)
        self.coin.inner_text.assert_not_called()
        self.name.inner_text.side_effect = ["甲的昵称", "乙的昵称"]
        with self.assertRaises(ActivityError):
            web_balance(self.path)

    def test_generic_nickname_never_opens_browser(self):
        for nickname in ("道聚城用户", "QQ用户", "腾讯用户", " 游客 ", "未登录", "--", " ", None):
            with self.subTest(nickname=nickname):
                write_json(self.path / "session.json", {**self.session, "nickname": nickname})
                with self.assertRaises(ActivityError):
                    web_balance(self.path, visible=True)
        self.browser.assert_not_called()

    def test_same_nickname_or_forum_identity_on_another_account_rejected_before_opening(self):
        write_json(self.other / "session.json", {"uin": "654321", "nickname": " 甲的昵称 "})
        with self.assertRaises(ActivityError):
            web_balance(self.path)
        write_json(self.other / "session.json", {"uin": "654321", "nickname": "乙的昵称"})
        write_json(self.other / "forum_identity.json", {"uin": "654321", "author": "论坛甲"})
        with self.assertRaises(ActivityError):
            web_balance(self.path)
        self.browser.assert_not_called()

    def test_forum_and_assistant_must_belong_to_same_account(self):
        write_json(self.path / "forum_identity.json", {"uin": "654321", "author": "论坛甲"})
        with self.assertRaises(ActivityError):
            web_balance(self.path)
        self.browser.assert_not_called()

    def test_switch_during_query_rejected_even_if_page_nickname_still_matches(self):
        def change_account():
            write_json(self.path / "session.json", {**self.session, "uin": "654321"})
            write_json(self.path / "forum_identity.json", {"uin": "654321", "author": "论坛甲"})
            return "23"

        self.coin.inner_text.side_effect = change_account
        with self.assertRaises(ActivityError):
            web_balance(self.path)

    def test_visible_window_closed_by_user_returns_no_result(self):
        self.page.is_closed.return_value = True
        self.wait.side_effect = BrowserError("closed")
        self.assertIsNone(web_balance(self.path, visible=True))
        self.coin.inner_text.assert_not_called()

    def test_background_login_required_does_not_click_or_open_another_window(self):
        self.wait.side_effect = BrowserTimeout("timeout")
        self.exit_link.is_visible.return_value = False
        with self.assertRaises(DaojuLoginRequired):
            web_balance(self.path)
        self.browser.assert_called_once_with(self.path, visible=False)
        self.exit_link.click.assert_not_called()
        self.coin.inner_text.assert_not_called()

    def test_missing_balance_while_signed_in_does_not_request_new_login(self):
        self.wait.side_effect = BrowserTimeout("timeout")
        with self.assertRaises(ActivityError) as failure:
            web_balance(self.path)
        self.assertNotIsInstance(failure.exception, DaojuLoginRequired)
        self.exit_link.click.assert_not_called()
