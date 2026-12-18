"""信用分和黑钻只用模拟授权，不访问真实服务。"""
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

import credit_diamond as cd
from desktop_storage import read_json, write_json


class AccountQueriesTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "account"
        self.directory.mkdir()
        self.uin = "123456"
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        mocks.enter_context(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.credit = mocks.enter_context(patch.object(cd, "query_credit", return_value={"score": 0, "raw": "private"}))
        self.diamond = mocks.enter_context(patch.object(
            cd, "query_black_diamond", return_value={"expire": "2027-01-23 23:59:59", "raw": "private"}))
        self.queries = cd.AccountQueries()
        self.addCleanup(self.queries.close)

    def authorize(self):
        write_json(self.directory / cd.CREDIT_COOKIE_FILE, {"uin": self.uin, "cookie": "mock"})
        write_json(self.directory / cd.PAY_CREDENTIAL_FILE, {"openid": "local", "openkey": "mock"})

    def values(self):
        return self.queries.values(self.directory, self.uin)

    def finish(self):
        deadline = time.monotonic() + 2
        while any(cell.pending for cell in self.queries.cells.values()):
            self.assertLess(time.monotonic(), deadline)
            self.queries.poll()
            time.sleep(0.005)
        return self.values()

    def test_missing_grants_never_trigger_scan_or_request(self):
        with patch.object(cd, "_credit_login") as scan:
            self.values()
            self.assertEqual(self.finish(), ("去授权", "重新登录"))
            scan.assert_not_called()
        self.credit.assert_not_called()
        self.diamond.assert_not_called()

    def test_assistant_login_queries_diamond_without_pay_login(self):
        write_json(self.directory / "session.json",
                   {"uin": "o00" + self.uin, "appOpenid": "assistant", "accessToken": "mock"})
        with patch.object(cd, "_credit_login") as scan:
            self.values()
            self.assertEqual(self.finish(), ("去授权", "2027-01-23"))
            scan.assert_not_called()
        self.credit.assert_not_called()
        self.diamond.assert_called_once_with("assistant", "mock", "1105742785")
        self.assertFalse((self.directory / cd.PAY_CREDENTIAL_FILE).exists())

    def test_scan_saves_only_matching_credit_and_never_blocks_login(self):
        from desktop_login import webview_dual_login

        write_json(self.directory / "session.json", {"uin": self.uin})
        context = object()
        page = Mock(context=context)
        page.is_closed.return_value = False

        @contextmanager
        def scan(on_qr, closed):
            yield "assistant-key", "assistant-id", page

        with patch("webview_dual.scan", scan), patch("login_new_account.main", return_value=0), patch(
                "login_new_account.nc", Mock()), patch("sys.argv", []), patch(
                "desktop_login.check_website", return_value="已验证"), patch.object(cd, "credit_login") as callback:
            callback.side_effect = [{"uin": "654321", "cookie": "wrong"}, TimeoutError("private"),
                                    None, {"uin": self.uin, "cookie": "approved"}]
            for expected in ("不一致", "检查中断", "已跳过", "已保存", "已有授权"):
                self.assertTrue(webview_dual_login(self.directory, Mock(), Event()))
                self.assertIs(callback.call_args.args[0], context)
                notice = read_json(self.directory / "credit_login_status.json")
                self.assertIn(expected, notice["message"])
                self.assertNotIn("private", notice["message"])
                self.assertNotIn(self.uin, notice["message"])
                if expected in ("已保存", "已有授权"):
                    self.assertEqual(read_json(self.directory / cd.CREDIT_COOKIE_FILE),
                                     {"uin": self.uin, "cookie": "approved"})
                else:
                    self.assertFalse((self.directory / cd.CREDIT_COOKIE_FILE).exists())
                self.assertFalse((self.directory / "qq_oauth.json").exists())
            self.assertEqual(callback.call_count, 4)
            self.assertIs(callback.call_args.kwargs["page"], page)

    def test_skip_credit_keeps_verified_login_and_does_not_restart_scan(self):
        from desktop_login import LoginFlow

        flow = LoginFlow(self.directory)
        write_json(self.directory / "session.json", {"uin": self.uin})

        @contextmanager
        def scan(on_qr, closed):
            yield "assistant-key", "assistant-id", Mock()

        def render(stage, *_):
            if stage == "credit":
                self.assertEqual(flow.result, 0)
                flow.closed.set()

        with patch("webview_dual.scan", scan), patch("login_new_account.main", return_value=0), patch(
                "login_new_account.nc", Mock()), patch("sys.argv", []), patch(
                "desktop_login.check_website", return_value="已验证") as verify, patch("qq_login.main") as fallback:
            flow.run(render)
            verify.assert_called_once()
            fallback.assert_not_called()
        self.assertEqual(flow.result, 0)
        self.assertTrue(flow.closed.is_set())
        self.assertFalse((self.directory / cd.CREDIT_COOKIE_FILE).exists())

    def test_current_login_wins_over_legacy_pay_grant(self):
        self.authorize()
        write_json(self.directory / "session.json",
                   {"uin": self.uin, "appOpenid": "current", "accessToken": "current-key"})
        self.values()
        self.assertEqual(self.finish(), ("0", "2027-01-23"))
        self.diamond.assert_called_once_with("current", "current-key", "1105742785")

    def test_changed_qq_cannot_read_grants_or_store_new_ones(self):
        self.authorize()
        write_json(self.directory / "session.json",
                   {"uin": "654321", "appOpenid": "other", "accessToken": "other-key"})
        self.values()
        self.assertEqual(self.finish(), ("去授权", "重新登录"))
        self.assertFalse(cd.save_credit_grant(self.directory, {"uin": self.uin, "cookie": "new"}))
        self.assertEqual(read_json(self.directory / cd.CREDIT_COOKIE_FILE)["cookie"], "mock")
        self.credit.assert_not_called()
        self.diamond.assert_not_called()

    def test_expired_credit_does_not_block_direct_diamond(self):
        write_json(self.directory / "session.json",
                   {"uin": self.uin, "appOpenid": "account", "accessToken": "mock"})
        self.assertTrue(cd.save_credit_grant(self.directory, {"uin": self.uin, "cookie": "site"}))
        self.credit.side_effect = cd.GrantRequired
        self.values()
        self.assertEqual(self.finish(), ("去授权", "2027-01-23"))
        self.credit.assert_called_once_with("site", self.uin)
        self.diamond.assert_called_once()

    def test_auto_query_once_and_store_only_display_fields(self):
        self.authorize()
        for _ in range(10):
            self.values()
        self.assertEqual(self.finish(), ("0", "2027-01-23"))
        self.credit.assert_called_once()
        self.diamond.assert_called_once()
        for file in (cd.CREDIT_RESULT_FILE, cd.DIAMOND_RESULT_FILE):
            self.assertNotIn("raw", read_json(self.directory / file))

    def test_failure_waits_for_manual_retry(self):
        self.authorize()
        self.credit.side_effect = TimeoutError()
        self.values()
        self.assertEqual(self.finish(), ("重试", "2027-01-23"))
        self.credit.side_effect = None
        with patch("credit_diamond.time.monotonic", return_value=time.monotonic() + 310):
            self.assertFalse(self.queries.poll())
        self.assertEqual(self.finish(), ("重试", "2027-01-23"))
        self.credit.assert_called_once()
        self.queries.request(self.queries.cells[self.directory, "credit"])
        self.assertEqual(self.finish(), ("0", "2027-01-23"))
        self.assertEqual(self.credit.call_count, 2)
        self.diamond.assert_called_once()

    def test_denied_grant_does_not_affect_other_query(self):
        self.authorize()
        response = requests.Response()
        response.status_code = 401
        self.credit.side_effect = requests.HTTPError(response=response)
        self.values()
        self.assertEqual(self.finish(), ("去授权", "2027-01-23"))

    def test_wrong_account_and_expired_grant(self):
        self.authorize()
        write_json(self.directory / cd.PAY_CREDENTIAL_FILE,
                   {"openid": "mock", "openkey": "mock", "saved_at": 1, "expires_in": 60})
        self.uin = "654321"
        self.values()
        self.assertEqual(self.finish(), ("去授权", "重新登录"))
        self.credit.assert_not_called()
        self.diamond.assert_not_called()

    def test_login_missing_and_no_periodic_refresh(self):
        self.assertEqual(self.queries.values(self.directory, None), ("—", "—"))
        self.authorize()
        self.values()
        self.finish()
        with patch("credit_diamond.time.monotonic", return_value=time.monotonic() + 1801):
            self.assertFalse(self.queries.poll())
        self.assertEqual(self.finish(), ("0", "2027-01-23"))
        self.credit.assert_called_once()
        self.diamond.assert_called_once()

    def test_deleted_account_does_not_reappear(self):
        self.authorize()
        gate = Event()
        self.addCleanup(gate.set)
        entered = Event()

        def slow_credit(*_):
            entered.set()
            gate.wait(2)
            return {"score": 100}

        self.credit.side_effect = slow_credit
        self.values()
        self.assertTrue(entered.wait(1))
        deadline = time.monotonic() + 2
        while self.queries.cells[self.directory, "diamond"].pending:
            self.assertLess(time.monotonic(), deadline)
            self.queries.poll()
            time.sleep(0.005)
        self.assertEqual(self.values(), ("查询中", "2027-01-23"))
        self.queries.forget(self.directory)
        for file in self.directory.iterdir():
            file.unlink()
        self.directory.rmdir()
        gate.set()
        deadline = time.monotonic() + 2
        while self.queries.results.empty():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.005)
        self.queries.poll()
        self.assertFalse(self.directory.exists())


class QueryResponseTests(TestCase):
    def test_credit_login_distinguishes_pending_confirmation_from_network_timeout(self):
        context = Mock()
        page = context.new_page.return_value
        page.is_closed.return_value = False
        for frames, expected in [([Mock(url="https://xui.ptlogin2.qq.com/cgi-bin/xlogin")], "QQ 登录页"),
                                 ([], "未收到")]:
            page.frames = frames
            with self.subTest(expected=expected), patch.object(cd.time, "monotonic", side_effect=[0, 9]):
                with self.assertRaisesRegex(cd.CreditLoginError, expected):
                    cd.credit_login(context, Event())
        self.assertEqual(page.close.call_count, 2)
        context.cookies.assert_not_called()

    def test_pending_qq_shows_existing_page_once_and_close_skips(self):
        context = Mock()
        page = Mock()
        page.frames = [Mock(url="https://xui.ptlogin2.qq.com/cgi-bin/xlogin")]
        page.url = "https://graph.qq.com/oauth2.0/authorize"
        page.is_closed.side_effect = [False, False, False, True, True]
        confirm = Mock()
        with patch.object(cd.time, "monotonic", side_effect=[0, 1, 2, 12]):
            self.assertIsNone(cd.credit_login(context, Event(), page=page, on_confirm=confirm))
        confirm.assert_called_once_with(page)
        context.new_page.assert_not_called()
        context.cookies.assert_not_called()
        page.goto.assert_called_once()

    def test_credit_login_accepts_delayed_callback_and_checks_login_status(self):
        context = Mock()
        page = context.new_page.return_value
        page.is_closed.return_value = False
        context.cookies.return_value = [
            {"domain": ".qq.com", "name": "uin", "value": "o00123456"},
            {"domain": "gamecredit.qq.com", "name": "gs_id", "value": "mock"}]

        def delayed_response(_):
            response = Mock(url=cd.CREDIT_ORIGIN + "/connect?code=sample", ok=True)
            response.frame.url = cd.CREDIT_REDIRECT + "&state=current&code=sample"
            page.on.call_args.args[1](response)

        page.wait_for_timeout.side_effect = delayed_response
        context.request.get.return_value.json.return_value = {"err": 0, "data": {"login_type": "1"}}
        with patch.object(cd.time, "monotonic", side_effect=[0, 5]), patch.object(
                cd.secrets, "token_urlsafe", return_value="current"):
            self.assertEqual(cd.credit_login(context, Event()), {"uin": "123456", "cookie": "gs_id=mock"})
        page.close.assert_called_once()
        context.request.get.return_value.json.return_value = {"err": -6}
        with self.assertRaisesRegex(cd.CreditLoginError, "未确认"):
            cd.credit_login(context, Event())
        context.cookies.assert_called_once()

    def test_credit_callback_is_bound_to_state_and_only_saves_credit_cookies(self):
        context = Mock()
        context.cookies.return_value = [
            {"domain": ".qq.com", "name": "uin", "value": "o00123456"},
            {"domain": ".qq.com", "name": "other", "value": "private"},
            {"domain": "gamecredit.qq.com", "name": "gs_id", "value": "mock"}]
        callback = cd.CREDIT_REDIRECT + "&state=current&code=mock"
        for bad in (callback.replace("current", "old"), callback.replace("qq.com", "example.org"),
                    callback.replace("https:", "http:"), callback.replace("&code=mock", "")):
            self.assertIsNone(cd._credit_grant(context, "current", bad))
        context.cookies.assert_not_called()
        self.assertEqual(cd._credit_grant(context, "current", callback), {"uin": "123456", "cookie": "gs_id=mock"})
        context.cookies.return_value.append({"domain": ".qq.com", "name": "p_uin", "value": "o654321"})
        self.assertIsNone(cd._credit_grant(context, "current", callback))

    def test_credit_denial_is_not_a_transient_error(self):
        with patch.object(cd, "_query_json", return_value={"err": -6, "data": None}) as query:
            with self.assertRaises(cd.GrantRequired):
                cd.query_credit("mock")
            query.assert_called_once()

    def test_unknown_diamond_payload_is_not_inactive_membership(self):
        with patch.object(cd, "_query_json", return_value={"ret": 0}):
            with self.assertRaises(ValueError):
                cd.query_black_diamond("mock", "mock")

    def test_zero_credit_is_valid(self):
        with patch.object(cd, "_query_json", side_effect=[{}, {"data": {"creditScore": 0}}]):
            self.assertEqual(cd.query_credit("mock"), {"score": "0"})

    def test_expiry_formats_and_no_membership(self):
        for response, expected in [
                ({"service": [{"end_time": "2027-04-30 10:20:30"}]}, "2027-04-30"),
                ({"endTime": "2027-05-01T00:00:00"}, "2027-05-01"),
                ({"services": []}, "未开通")]:
            with self.subTest(response=response), patch.object(cd, "_query_json", return_value={"ret": 0, **response}):
                result = cd.query_black_diamond("mock", "mock")
                self.assertEqual(cd._display("diamond", result["expire"]), expected)
