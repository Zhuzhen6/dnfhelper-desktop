"""只使用临时账户和模拟控件，验证首页和资产页的查询状态。"""
from datetime import datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from activity_config import default_config, save_config
from desktop_details import AccountDetails, compact_assets
from desktop_overview import ASSET_GROUPS, asset_cells, asset_times, read_overview, record_assets, show_overview
from desktop_storage import write_json


class AssetDisplayTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.path)}))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.now = self.enterContext(patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 28, 9, 30)))
        self.settings = {"enabled": ["chronicle", "phone", "xinyue", "daoju"]}

    def test_zero_and_unknown_fields_have_distinct_text(self):
        record_assets(self.path, {"fragments": 0, "xinyue_team": 0, "diamond": "未开通"})
        row = read_overview(self.path)
        cells = asset_cells(row, self.settings)
        self.assertEqual(cells["fragments"], "0")
        self.assertEqual(cells["xinyue_team"], "0/2")
        self.assertEqual(cells["xinyue_coins"], "未查询")
        self.assertEqual(cells["diamond"], "未开通")
        self.assertEqual(asset_times(row, cells), "更新于 12-28 09:30")
        text = compact_assets(row, self.settings)
        self.assertIn("碎片 0", text)
        self.assertIn("队伍 0/2", text)

    def test_errors_keep_last_balance_separate_and_expired_activities_are_disabled(self):
        record_assets(self.path, {"fragments": 0, "daoju": 52, "phone_points": 6})
        self.now.return_value = datetime(2026, 12, 28, 11, 20)
        errors = {"fragments": "请求频繁", "daoju": "未授权", "phone_points": "查询失败",
                  **dict.fromkeys(ASSET_GROUPS["xinyue"], "需绑定")}
        record_assets(self.path, {"diamond": "未开通"}, errors=errors)
        row = read_overview(self.path)
        cells = asset_cells(row, self.settings)
        self.assertEqual(cells, {**errors, "diamond": "未开通"})
        moments = asset_times(row, cells)
        for label in ("更新于 12-28 11:20", "上次记录 12-28 09:30", "碎片 0", "聚豆 52", "手机积分 6"):
            self.assertIn(label, moments)
        text = compact_assets(row, self.settings)
        self.assertIn("聚豆 未授权", text)
        self.assertNotIn("52", text)
        self.assertEqual(text.count("需绑定"), 1)
        self.now.return_value = datetime(2030, 1, 1)
        self.assertEqual(asset_cells(row, self.settings)["phone_points"], "未启用")

    def test_selection_takes_priority_over_loading_and_unknown_errors_are_hidden(self):
        row = {"assets": {"daoju": 8}, "errors": {"fragments": "private", "daoju": "未授权"}}
        selected = {"enabled": ["chronicle"]}
        self.assertEqual(asset_cells(row, selected)["fragments"], "查询失败")
        cells = asset_cells(row, selected, refreshing=True)
        self.assertEqual(cells["fragments"], "查询中")
        self.assertEqual(cells["diamond"], "查询中")
        self.assertEqual(cells["daoju"], "未启用")
        self.assertNotIn("private", compact_assets(row, selected))

    def test_partial_refresh_keeps_other_balances_visible(self):
        row = {"assets": {"fragments": 0, "phone_points": 6, "diamond": "未开通"}}
        cells = asset_cells(row, self.settings, refreshing={"daoju"})
        self.assertEqual(cells["daoju"], "查询中")
        self.assertEqual(cells["fragments"], "0")
        self.assertEqual(cells["phone_points"], "6")
        self.assertEqual(cells["diamond"], "未开通")

    def test_refreshing_changes_detail_without_file_changes_and_expired_login_points_to_authorization(self):
        details = AccountDetails.__new__(AccountDetails)
        details.display_signature = None
        details.frame, details.identity, details.tasks, details.note = Mock(), Mock(), Mock(), Mock()
        details.tasks.get_children.return_value = ()
        account = {"name": "示例", "enabled": False}
        save_config(self.path, {**default_config(), "enabled": ["phone"]})
        write_json(self.path / "result.json", {"auth_expired": True})
        record_assets(self.path, {"phone_points": 0})
        details.show(account, self.path)
        self.assertIn("手机积分 0", details.identity.set.call_args.args[0])
        self.assertIn("补齐授权", details.note.set.call_args.args[0])
        details.show(account, self.path, refreshing=True)
        self.assertIn("手机积分 查询中", details.identity.set.call_args.args[0])
        self.now.return_value = datetime(2030, 1, 1)
        details._check_activities()
        self.assertIn("手机积分 未启用", details.identity.set.call_args.args[0])
        self.assertIn("黑钻到期 查询中", details.identity.set.call_args.args[0])
        details.show(account, self.path)
        self.assertIn("黑钻到期 未查询", details.identity.set.call_args.args[0])

    def test_actions_target_selected_account_and_disable_during_refresh(self):
        accounts = [{"id": "a", "name": "甲"}, {"id": "b", "name": "乙"}]
        app = SimpleNamespace(root=Mock(), accounts=accounts, selected_identifier="a", statuses={},
                              account_path=lambda a: self.path / a["id"], assets_refreshing=Mock(return_value=False),
                              refreshing_groups=Mock(return_value=False),
                              account_snapshots={a["id"]: (None, {}, {}, "", {}) for a in accounts},
                              complete_authorization=Mock(), enqueue=Mock())
        table, history = Mock(), Mock()
        table.selection.return_value = ("b",)
        table.get_children.return_value = ("a", "b")
        history.selection.return_value = ()
        history.get_children.return_value = ()
        self.enterContext(patch("desktop_overview._table", side_effect=[table, history]))
        self.enterContext(patch("desktop_overview.reminders", return_value=[]))
        self.enterContext(patch("desktop_overview.tk.StringVar"))
        window = self.enterContext(patch("desktop_overview.tk.Toplevel")).return_value
        window.winfo_screenwidth.return_value, window.winfo_screenheight.return_value = 1440, 900
        self.enterContext(patch("tkinter.scrolledtext.ScrolledText"))
        widgets = self.enterContext(patch("desktop_overview.ttk"))
        show_overview(app)
        commands = {call.kwargs["text"]: call.kwargs["command"] for call in widgets.Button.call_args_list}
        commands["补齐授权"]()
        app.complete_authorization.assert_called_once_with(accounts[1], parent=window)
        commands["刷新所选账户"]()
        app.enqueue.assert_called_once_with(accounts[1], "assets")
        app.assets_refreshing.return_value = True
        app.refresh_overview()
        commands["补齐授权"]()
        commands["刷新所选账户"]()
        self.assertEqual(app.complete_authorization.call_count, 1)
        self.assertEqual(app.enqueue.call_count, 1)
        widgets.Button.return_value.configure.assert_called_with(state="disabled")
