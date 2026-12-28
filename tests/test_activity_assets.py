"""资产刷新仅允许查询接口，使用临时目录和离线响应。"""
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from activity_assets import refresh_assets
from activity_catalog import BEIJING
from activity_config import default_config, save_config
from activity_daoju import BALANCE
from activity_daoju_web import DAOJU_MANUAL, DaojuLoginRequired
from activity_http import ActivityError
from desktop_overview import asset_cells, asset_times, changes, clear_grant_errors, read_overview, record_assets, reminders
from desktop_storage import write_json


class AssetTests(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.session = {"uin": "o0123456", "userId": "321", "token": "offline", "appOpenid": "account-openid",
                        "accessToken": "account-token"}
        write_json(self.directory / "session.json", self.session)
        self.settings = {**default_config("uin=o123456; acctype=qc; openid=mock; access_token=offline; appid=1105742785"),
                         "daoju_cookie": "uin=o123456; skey=djc-key"}
        self.now = self.enterContext(patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 28)))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("禁止联网")))
        self.peak = Mock(return_value={"code": 200, "data": {"point": "0"}})
        self.enterContext(patch.dict("sys.modules", {"peak_client": SimpleNamespace(call=self.peak)}))
        self.diamond = self.enterContext(patch("credit_diamond.query_black_diamond",
                                               return_value={"expire": "2027-01-01 23:59:59"}))
        self.http = self.enterContext(patch("activity_assets.ActivityHttp")).return_value
        self.http.request.side_effect = self.request
        self.http.json.side_effect = self.ide
        self.log = StringIO()
        self.enterContext(redirect_stdout(self.log))
        self.calls = []
        self.role = {"area_id": 1, "role_id": "2", "game_open_id": "123456"}

    def ide(self, method, url, **options):
        if method == "GET":
            self.assertEqual(url, "https://comm.ams.game.qq.com/ide/page/3_Rsi2sk")
            return {"flows": {"414203": {"sIdeToken": "test"}}}
        self.assertEqual(options["data"]["iChartId"], "414203")
        self.calls.append("手机积分")
        return {"jData": {"bindFlag": 0, "iIntegral": 6, "isMonthDo": 0}}

    def request(self, method, url, **options):
        if url == BALANCE:
            self.assertEqual(method, "GET")
            self.calls.append("聚豆")
            data = {"ret": 0, "balance": {"28": 10}}
        elif url.endswith("/GetBindRole"):
            self.calls.append("心悦角色")
            data = {"ret": 0, "roles": [self.role]} if self.role else {"ret": 300015, "roles": []}
        else:
            self.assertEqual(url, "https://agw.xinyue.qq.com/amp2.WPESrv/WPEIndex")
            flow = options["json"]["flow_id"]
            self.calls.append(flow)
            result = {"131053": {"value": 4}, "131111": {"num": 0},
                      "131049": {"remain": 15}, "131050": {"remain": 20}, "131051": {"remain": 2}}
            self.assertIn(flow, result)
            data = {"ret": 0, "data": {"ret": 0, **result[flow]}}
        return Mock(is_redirect=False, text=json.dumps(data))

    def execute(self, enabled=None, *, stale_only=False):
        if enabled is not None:
            self.settings["enabled"] = enabled
        save_config(self.directory, self.settings)
        return refresh_assets(self.directory, stale_only=stale_only)

    def test_queries_only_and_retains_zero_values(self):
        self.assertEqual(self.execute(), 0)
        self.assertEqual(self.calls, ["手机积分", "心悦角色", "131053", "131111", "131049", "131050", "131051", "聚豆"])
        self.peak.assert_called_once_with("POST", "/yoyo/dnf/getuseractivitytopinfo", session=self.session)
        self.diamond.assert_called_once()
        row = read_overview(self.directory)
        self.assertEqual(row["assets"], {"fragments": 0, "daoju": 10, "phone_points": 6, "xinyue_team": 0,
                                         "xinyue_level": "心悦 VIP2", "xinyue_points": 15, "xinyue_coins": 20,
                                         "xinyue_tickets": 2, "diamond": "2027-01-01"})
        self.assertEqual(row["days"]["2026-12-28"]["receipts"], [])
        self.assertFalse((self.directory / "result.json").exists())
        self.http.session.close.assert_called_once()
        for value in ("碎片 0", "手机积分 6", "聚豆 10", "队伍 0/2", "心悦 VIP2", "成就点 15",
                      "勇士币 20", "抽奖券 2", "黑钻到期 2027-01-01"):
            self.assertIn(value, self.log.getvalue())

    def test_disabled_and_expired_not_queried_diamond_always_refreshed(self):
        self.now.return_value = datetime(2030, 1, 1)
        self.diamond.return_value = {"expire": "未开通"}
        self.assertEqual(self.execute(["phone", "forum"]), 0)
        self.peak.assert_not_called()
        self.http.request.assert_not_called()
        self.http.json.assert_not_called()
        self.assertEqual(read_overview(self.directory)["assets"], {"diamond": "未开通"})

    def test_partial_failure_preserves_previous_balances_and_records_confirmed_deltas(self):
        self.now.return_value = datetime(2026, 12, 27)
        record_assets(self.directory, {"fragments": 5, "daoju": 9, "diamond": "2026-12-31"})
        self.now.return_value = datetime(2026, 12, 28)
        self.role = None
        self.peak.side_effect = ActivityError("temporary 123456 offline https://example.org token=private", 429)
        self.http.json.side_effect = TimeoutError("account-token")
        self.assertEqual(self.execute(), 1)
        self.assertEqual(self.calls, ["心悦角色", "聚豆"])
        row = read_overview(self.directory)
        self.assertEqual(row["assets"], {"fragments": 5, "daoju": 10, "diamond": "2027-01-01"})
        self.assertEqual(row["dates"]["fragments"][:10], "2026-12-27")
        self.assertEqual(changes(row["days"]["2026-12-28"]), "聚豆 +1，黑钻 +1 天")
        self.assertEqual(row["errors"]["fragments"], "请求频繁")
        self.assertEqual(row["errors"]["phone_points"], "查询失败")
        for field in ("xinyue_level", "xinyue_team", "xinyue_points", "xinyue_coins", "xinyue_tickets"):
            self.assertEqual(row["errors"][field], "需绑定")
        log = self.log.getvalue()
        for word in ("请求频繁", "网络连接失败", "确认绑定"):
            self.assertIn(word, log)
        for private in ("123456", "private", "token", "offline", "example.org", "djc-key"):
            self.assertNotIn(private, log)
            self.assertNotIn(private, str(row))

    def test_no_authorization_or_mismatched_account_records_only_safe_status(self):
        self.settings.update(web_cookie="uin=o654321; skey=offline", daoju_cookie="")
        write_json(self.directory / "session.json", {"uin": "123456"})
        self.assertEqual(self.execute(), 1)
        row = read_overview(self.directory)
        self.assertFalse(row["assets"])
        self.assertFalse(row["dates"])
        self.assertEqual(len(row["errors"]), 9)
        self.assertEqual(set(row["errors"].values()), {"未授权"})
        self.assertIn("补齐授权", self.log.getvalue())
        self.peak.assert_not_called()
        self.diamond.assert_not_called()
        self.http.request.assert_not_called()
        self.http.json.assert_not_called()

    def test_incomplete_website_authorization_does_not_attempt_phone_query(self):
        self.settings.update(web_cookie="uin=o123456")
        self.assertEqual(self.execute(["phone"]), 1)
        self.assertEqual(read_overview(self.directory)["errors"], {"phone_points": "未授权"})
        self.http.json.assert_not_called()

    def test_diamond_http_errors_hide_response_and_request_details(self):
        for code, status in ((401, "未授权"), (429, "请求频繁"), (503, "查询失败")):
            with self.subTest(code=code):
                self.diamond.side_effect = requests.HTTPError(
                    "https://example.org/?token=private", response=Mock(status_code=code))
                self.assertEqual(self.execute([]), 1)
                self.assertEqual(read_overview(self.directory)["errors"], {"diamond": status})
        self.assertNotIn("private", self.log.getvalue())

    def test_bad_or_closed_results_never_zero_out_assets(self):
        self.peak.return_value = {"data": {"point": 5, "isClose": True}}
        self.diamond.return_value = {"expire": "invalid-expire"}
        self.assertEqual(self.execute(["chronicle"]), 1)
        row = read_overview(self.directory)
        self.assertFalse(row["assets"])
        self.assertEqual(row["errors"], {"fragments": "查询失败", "diamond": "查询失败"})
        self.assertNotIn("invalid-expire", self.log.getvalue())

    def test_manual_retry_updates_balance_and_clears_error_only_for_recovered_group(self):
        record_assets(self.directory, {"fragments": 13, "daoju": 2})
        self.peak.side_effect = ActivityError("https://example.org/?token=private", 403)
        self.http.request.side_effect = ActivityError("接口繁忙", 190001)
        self.assertEqual(self.execute(["chronicle", "daoju"]), 1)
        row = read_overview(self.directory)
        self.assertEqual(row["errors"], {"fragments": "未授权", "daoju": "请求频繁"})
        self.assertEqual(row["assets"]["fragments"], 13)
        self.peak.side_effect = None
        self.assertEqual(self.execute(["chronicle"]), 0)
        row = read_overview(self.directory)
        self.assertEqual(row["errors"], {"daoju": "请求频繁"})
        self.assertEqual(row["assets"]["fragments"], 0)
        self.assertEqual(row["assets"]["daoju"], 2)
        self.assertNotIn("private", self.log.getvalue())

    def test_automatic_refresh_limits_queries_to_missing_groups_and_full_refresh_rechecks_all(self):
        record_assets(self.directory, {"fragments": 6, "diamond": "2027-01-01"})
        self.assertEqual(self.execute(["chronicle", "daoju"], stale_only=True), 0)
        self.assertEqual(self.calls, ["聚豆"])
        self.assertEqual(refresh_assets(self.directory, stale_only=True), 0)
        self.assertEqual(self.calls, ["聚豆"])
        self.peak.assert_not_called()
        self.diamond.assert_not_called()
        self.assertEqual(refresh_assets(self.directory), 0)
        self.assertEqual(self.calls, ["聚豆", "聚豆"])
        self.peak.assert_called_once()
        self.diamond.assert_called_once()

    def linked_forum(self):
        self.session["nickname"] = "演示用户"
        write_json(self.directory / "session.json", self.session)
        write_json(self.directory / "forum_identity.json", {"uin": "123456", "author": "论坛昵称"})
        (self.directory / "forum_browser").mkdir()
        self.settings["daoju_cookie"] = ""
        return self.enterContext(patch("activity_assets.web_balance", return_value=0))

    def test_web_fallback_records_zero_without_grant_and_retains_it_when_logged_out(self):
        browser = self.linked_forum()
        self.assertEqual(self.execute(["daoju", "forum"]), 0)
        browser.assert_called_once_with(self.directory)
        row = read_overview(self.directory)
        self.assertEqual(row["assets"]["daoju"], 0)
        self.assertEqual(reminders(self.directory, self.session, {}, self.settings), [DAOJU_MANUAL])
        self.assertEqual(self.execute(stale_only=True), 0)
        browser.assert_called_once()
        browser.side_effect = DaojuLoginRequired("需登录")
        self.assertEqual(self.execute(), 1)
        failed = read_overview(self.directory)
        cells = asset_cells(failed, self.settings)
        self.assertEqual(cells["daoju"], "待登录")
        self.assertIn("聚豆 0", asset_times(failed, cells))
        self.assertEqual(failed["dates"]["daoju"], row["dates"]["daoju"])
        self.assertEqual(reminders(self.directory, self.session, {}, self.settings), ["道聚城需授权"])
        self.assertIn("快捷查聚豆", self.log.getvalue())
        self.settings["daoju_cookie"] = "uin=o123456; skey=mock"
        clear_grant_errors(self.directory, "daoju")
        self.assertFalse(reminders(self.directory, self.session, {}, self.settings))
        self.assertEqual(self.execute(), 0)
        self.assertNotIn("daoju_web_only", read_overview(self.directory))
        self.assertEqual(read_overview(self.directory)["assets"]["daoju"], 10)
        self.assertEqual(browser.call_count, 2)

    def test_queued_login_refresh_keeps_recent_web_balance_and_updates_other_groups(self):
        browser = self.linked_forum()
        save_config(self.directory, {**self.settings, "enabled": ["daoju", "chronicle"]})
        record_assets(self.directory, {"daoju": 0, "fragments": 7}, daoju_web_only=True)
        self.assertEqual(refresh_assets(self.directory, after_login=True), 0)
        browser.assert_not_called()
        self.assertEqual(read_overview(self.directory)["assets"]["fragments"], 0)
        self.assertIn("沿用刚从道聚城官网", self.log.getvalue())
        self.now.return_value += timedelta(hours=1)
        self.assertEqual(refresh_assets(self.directory, after_login=True), 0)
        browser.assert_called_once_with(self.directory)

    def test_never_opens_browser_for_throttling_wrong_qq_or_missing_forum(self):
        browser = self.linked_forum()
        self.settings["daoju_cookie"] = "uin=o123456; skey=offline"
        for error in (ActivityError("请求频繁", 429), OSError("未连接")):
            self.http.request.side_effect = error
            self.assertEqual(self.execute(["daoju"]), 1)
        self.settings["daoju_cookie"] = "uin=o234567; skey=offline"
        self.assertEqual(self.execute(), 1)
        self.settings["daoju_cookie"] = ""
        (self.directory / "forum_identity.json").unlink()
        self.assertEqual(self.execute(), 1)
        browser.assert_not_called()

    def test_account_change_before_saving_discards_results(self):
        browser = self.linked_forum()
        def switched(path):
            write_json(path / "session.json", {**self.session, "uin": "999999"})
            return 88
        browser.side_effect = switched
        self.assertEqual(self.execute(["daoju"]), 2)
        self.assertFalse(read_overview(self.directory)["assets"])

    def test_automatic_refresh_checks_only_stale_groups_at_hour_boundary(self):
        record_assets(self.directory, {"fragments": 5, "daoju": 9})
        self.now.return_value += timedelta(minutes=59)
        record_assets(self.directory, {"diamond": "未开通", "daoju": 10})
        self.assertEqual(self.execute(["chronicle", "daoju"], stale_only=True), 0)
        self.peak.assert_not_called()
        self.now.return_value += timedelta(minutes=1)
        self.assertEqual(refresh_assets(self.directory, stale_only=True), 0)
        self.peak.assert_called_once()
        self.diamond.assert_not_called()
        self.http.request.assert_not_called()

    def test_only_ungranted_daoju_missing_explains_other_eight_balances(self):
        self.assertEqual(self.execute(), 0)
        self.settings["daoju_cookie"] = ""
        record_assets(self.directory, {}, errors={"daoju": "未授权"})
        self.calls.clear()
        self.log.seek(0)
        self.log.truncate()
        self.assertEqual(self.execute(stale_only=True), 1)
        self.assertFalse(self.calls)
        self.assertIn("沿用 8 项近期资产记录", self.log.getvalue())
        self.assertIn("[道聚城] 未授权", self.log.getvalue())
        self.assertIn("已保留原有资产记录", self.log.getvalue())
        self.assertNotIn("更新 0 项", self.log.getvalue())

    def test_startup_refresh_after_midnight_even_within_one_hour(self):
        self.now.return_value = datetime(2026, 12, 28, 23, 59)
        record_assets(self.directory, {"fragments": 0, "diamond": "未开通"})
        self.now.return_value += timedelta(minutes=2)
        self.assertEqual(self.execute(["chronicle"], stale_only=True), 0)
        self.peak.assert_called_once()
        self.diamond.assert_called_once()
        self.assertIn("2026-12-29", read_overview(self.directory)["days"])

    def test_automatic_refresh_reuses_same_account_diamond_cache_on_beijing_day(self):
        stamp = datetime(2026, 12, 28, 0, 1, tzinfo=BEIJING)
        write_json(self.directory / "blackdiamond_result.json",
                   {"uin": "123456", "updated_at": stamp.timestamp(), "expire": "2027-02-01 23:59:59"})
        self.assertEqual(self.execute([], stale_only=True), 0)
        self.diamond.assert_not_called()
        self.assertEqual(read_overview(self.directory)["assets"]["diamond"], "2027-02-01")
        for owner, age, expire in (("654321", 0, "2027-02-01"), ("123456", 1, "2027-02-01"),
                                   ("123456", 0, "bad-private")):
            with self.subTest(owner=owner, age=age, expire=expire):
                self.diamond.reset_mock()
                write_json(self.directory / "blackdiamond_result.json",
                           {"uin": owner, "updated_at": (stamp - timedelta(days=age)).timestamp(), "expire": expire})
                with patch("desktop_overview.due_asset_groups", return_value={"diamond"}):
                    self.assertEqual(refresh_assets(self.directory, stale_only=True), 0)
                self.diamond.assert_called_once()
                self.assertEqual(read_overview(self.directory)["assets"]["diamond"], "2027-01-01")
        self.assertNotIn("bad-private", self.log.getvalue())

    def test_read_error_and_failed_snapshot_have_distinct_worker_status(self):
        with patch("desktop_overview.record_assets", side_effect=OSError("directory-token")):
            self.assertEqual(self.execute([]), 2)
        write_json(self.directory / "session.json", [])
        self.assertEqual(refresh_assets(self.directory), 2)
        self.diamond.assert_called_once()
        self.assertNotIn("directory-token", self.log.getvalue())
