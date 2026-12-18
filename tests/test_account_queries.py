"""信用分和黑钻只用模拟授权，不访问真实服务。"""
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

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
        with patch.object(cd, "_credit_login") as scan, patch.object(cd, "_pay_login") as pay:
            self.values()
            self.assertEqual(self.finish(), ("去授权", "去授权"))
            scan.assert_not_called()
            pay.assert_not_called()
        self.credit.assert_not_called()
        self.diamond.assert_not_called()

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
        self.assertEqual(self.finish(), ("去授权", "去授权"))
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
