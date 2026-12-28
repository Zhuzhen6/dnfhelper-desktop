"""提醒只读取虚构账户和临时文件，不访问其他服务。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from activity_config import default_config, save_config
from desktop_notices import _collect, homepage_notice
from desktop_storage import read_json, write_json


class DesktopNoticeTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.enterContext(patch("desktop_notices.webbrowser.open", side_effect=AssertionError("禁止打开网页")))
        self.enterContext(patch("desktop_notices.deadlines", return_value=[
            ("2026-12-31 23:59:59", "测试活动", "https://dnf.qq.com/")]))
        self.clock = self.enterContext(patch("desktop_notices.beijing_stamp", return_value="2026-12-31 23:59:59"))
        self.app = SimpleNamespace(
            accounts=[{"name": "甲", "id": "a"}, {"name": "乙", "id": "b"}],
            account_path=lambda account: self.root / account["id"],
            account_snapshots={
                "a": (None, {}, {}, "未授权", None),
                "b": (None, {"uin": "123456", "userId": "789", "token": "mock"}, {}, "未授权", None),
            })

    def test_homepage_counts_accounts_and_does_not_open_or_check_anything(self):
        save_config(self.root / "a", {**default_config(), "enabled": ["forum", "daoju", "phone"]})
        self.assertEqual(homepage_notice(self.app),
                         "近期截止 1 项 · 待登录授权 1 个账户 · G 分待办 2 个账户")
        first, second = _collect(self.app)
        self.assertTrue(first.needs_authorization)
        self.assertIn("助手需扫码", first.alerts)
        self.assertIn("论坛需登录", first.alerts)
        self.assertFalse(second.needs_authorization)
        self.assertFalse(list(self.root.rglob("gpoints_notice.json")))

    def test_login_actions_are_scoped_and_unrelated_warnings_are_not_counted(self):
        self.app.accounts.pop(0)
        save_config(self.root / "b", {**default_config(), "enabled": ["forum", "daoju", "phone", "xinyue"]})
        self.app.account_snapshots["b"][2]["service_errors"] = {"xinyue": "登录已过期"}
        row = _collect(self.app)[0]
        self.assertTrue(row.needs_authorization)
        self.assertCountEqual(row.alerts, ["心悦需重新授权", "官网未授权", "道聚城需授权", "论坛需登录"])
        with patch("desktop_notices.reminders", return_value=["论坛用户组受限", "自动兑换待核实"]):
            self.assertFalse(_collect(self.app)[0].needs_authorization)
            text = homepage_notice(self.app)
            self.assertIn("待登录授权 0 个账户", text)
            self.assertIn("其他提醒 1 个账户", text)

    def test_credit_and_diamond_share_one_authorization_prompt_per_account(self):
        self.app.queries = SimpleNamespace(cells={
            (self.root / "a", "credit"): SimpleNamespace(text="去授权", pending=True),
            (self.root / "b", "credit"): SimpleNamespace(text="去授权", pending=False),
            (self.root / "b", "diamond"): SimpleNamespace(text="重新登录", pending=False),
        })
        first, second = _collect(self.app)
        self.assertEqual(first.alerts, ["助手需扫码"])
        self.assertEqual(second.alerts, ["信用分需授权", "黑钻需重新登录"])
        self.assertTrue(second.needs_authorization)
        text = homepage_notice(self.app)
        self.assertIn("待登录授权 2 个账户", text)
        self.assertNotIn("其他提醒", text)

    def test_mark_undo_and_disable_are_per_account_with_beijing_month_rollover(self):
        first, second = _collect(self.app)
        first.save(self.root / "a", True, "2026-12", True)
        second.save(self.root / "b", False, "2026-12", False)
        self.assertEqual(read_json(self.root / "a" / "gpoints_notice.json"), {"enabled": True, "done": "2026-12"})
        self.assertIn("G 分待办 0 个账户", homepage_notice(self.app))
        first, second = _collect(self.app)
        self.assertEqual(first.status("2026-12"), "本月已处理")
        self.assertEqual(second.status("2026-12"), "提醒已关闭")
        first.save(self.root / "a", True, "2026-12", True)
        self.assertIn("G 分待办 1 个账户", homepage_notice(self.app))
        _collect(self.app)[0].save(self.root / "a", True, "2026-12", True)
        self.clock.return_value = "2027-01-01 00:00:00"
        with self.assertRaises(ValueError):
            first.save(self.root / "a", True, "2026-12", True)
        self.assertIn("G 分待办 1 个账户", homepage_notice(self.app))
        self.assertEqual(_collect(self.app)[0].status("2027-01"), "本月待处理")
        self.assertEqual(_collect(self.app)[1].status("2027-01"), "提醒已关闭")

    def test_broken_file_is_not_overwritten_and_other_accounts_remain_visible(self):
        path = self.root / "a" / "gpoints_notice.json"
        write_json(path, ["bad file"])
        self.app.account_snapshots.pop("b")
        first, second = _collect(self.app)
        self.assertEqual(first.status("2026-12"), "读取失败")
        self.assertIn("本地记录异常", second.alerts[0])
        with self.assertRaises(ValueError):
            first.save(self.root / "a", True, "2026-12", True)
        self.assertEqual(read_json(path), ["bad file"])
        self.assertIn("G 分待办 1 个账户", homepage_notice(self.app))
