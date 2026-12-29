"""到期提醒只按所选账户的奖励证据显示，不以执行成功代替领取成功。"""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from activity_catalog import ACTIVITIES, PORTALS
from activity_config import default_config, save_config
from activity_http import ActivityError
from activity_ide import DXL_REWARDS, DXL_VOLUMES, IdeActivity
from desktop_notices import _Notice, _collect, _deadline_keys, _deadline_status, homepage_notice
from desktop_overview import deadlines


class DeadlineRewardTests(TestCase):
    def setUp(self):
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.enterContext(patch("activity_catalog.custom_activity_catalog", return_value={}))
        self.today = "2027-01-25"
        self.result = {}
        self.row = _Notice({}, [], activities=frozenset(("dxl26", "gbot26", "guide26")), result=self.result)

    def test_dates_include_today_and_third_day_ignore_outside_window(self):
        for day, wanted in ((24, False), (25, True), (28, True), (29, False)):
            self.assertEqual("dxl26" in _deadline_keys(deadlines(datetime(2027, 1, day))), wanted)
        self.assertEqual(_deadline_status(self.row, "kazan", self.today), "手动参与")
        self.assertEqual(_deadline_status(self.row, "festival26", self.today), "未勾选")
        self.assertEqual(_deadline_status(self.row, "dxl26", self.today), "尚未执行")
        self.assertEqual(_deadline_status(None, "dxl26", self.today), "请选择账户")

    def test_jianbao_deadline_is_independent_of_dxl_rewards(self):
        for day, wanted in ((20, False), (21, True), (24, True), (25, False)):
            self.assertEqual("jianbao26" in _deadline_keys(deadlines(datetime(2027, 1, day))), wanted)
        self.result["completed_rewards"] = {"dxl26": True}
        self.assertEqual(_deadline_status(None, "jianbao26", "2027-01-24"), "请选择账户")
        self.assertEqual(_deadline_status(self.row, "jianbao26", "2027-01-24"), "未勾选")
        self.row.activities |= {"jianbao26"}
        self.assertEqual(_deadline_status(self.row, "jianbao26", "2027-01-24"), "尚未执行")
        self.result.update(recoverable=["jianbao26"], recovery_day="2027-01-24")
        self.assertEqual(_deadline_status(self.row, "jianbao26", "2027-01-24"), "待补领")

    def test_confirmed_requires_all_rewards_and_execution_alone_stays_unknown(self):
        self.result["history"] = [{"activities": [{"id": "dxl26", "status": "执行完成"}]}]
        self.assertEqual(_deadline_status(self.row, "dxl26", self.today), "待核实")
        self.result["completed_rewards"] = {"gbot26": True, "dxl26": "true", "guide26": True}
        self.assertEqual(_deadline_status(self.row, "dxl26", self.today), "待核实")
        self.assertEqual(_deadline_status(self.row, "gbot26", self.today), "已确认领完")
        self.assertNotEqual(_deadline_status(self.row, "guide26", self.today), "已确认领完")
        self.result["completed_rewards"]["dxl26"] = False
        self.assertEqual(_deadline_status(self.row, "dxl26", self.today), "待补领")
        self.result["completed_rewards"]["dxl26"] = True
        self.assertEqual(_deadline_status(self.row, "dxl26", self.today), "已确认领完")

    def test_recovery_is_day_scoped_and_truncated_history_does_not_imply_no_execution(self):
        self.result.update(recoverable=["guide26"], recovery_day=self.today,
                           history=[{"activities": [{"id": "gbot26"}]}] * 30)
        self.assertEqual(_deadline_status(self.row, "guide26", self.today), "待补领")
        self.assertEqual(_deadline_status(self.row, "guide26", "2027-01-26"), "待核实")
        self.assertEqual(_deadline_status(self.row, "dxl26", self.today), "待核实")

    def test_per_account_summary_and_selection_have_separate_counts(self):
        self.enterContext(patch("activity_catalog.beijing_now", return_value=datetime(2027, 1, 25)))
        root = Path(self.enterContext(TemporaryDirectory()))
        app = SimpleNamespace(accounts=[{"id": "a"}, {"id": "b"}], account_path=lambda a: root / a["id"],
                              account_snapshots={})
        for uid, complete in (("a", True), ("b", False)):
            save_config(root / uid, {**default_config(), "enabled": ["dxl26"]})
            app.account_snapshots[uid] = (None, {}, {"completed_rewards": {"dxl26": complete}}, "", None)
        self.assertIn("1 个账户待补领", homepage_notice(app))
        one, two = _collect(app)
        self.assertEqual(_deadline_status(one, "dxl26", self.today), "已确认领完")
        self.assertEqual(_deadline_status(two, "dxl26", self.today), "待补领")

    def test_custom_activity_matching_uses_full_identity(self):
        name, end, url = ACTIVITIES["dxl26"]
        other = PORTALS["kazan"][2]
        with patch("desktop_notices.custom_activity_catalog", return_value={"custom_abc123": (name, end, other)}):
            self.assertEqual(_deadline_keys([(end, name, url), (end, name, other), (end, name, "unknown")]),
                             ["dxl26", "custom_abc123", None])

    def test_dxl_all_four_flags_based_on_final_query_and_not_success_codes(self):
        activity = IdeActivity(Mock(json=Mock(return_value={})), "dxl26", "", {"uin": "123456"},
                               {"web_cookie": "uin=o123456; skey=offline"})
        activity.query_binding = Mock(return_value=("1", "2"))
        partial = {"claims": {"base": 1, "three": 1, "quiz": 1}, "read": dict.fromkeys(DXL_VOLUMES, 1)}
        complete = {**partial, "claims": dict.fromkeys(DXL_REWARDS, 1)}
        for replies, expected in (([complete], True), ([partial, {"iRet": 0}, partial], False),
                                  ([partial, {"iRet": 0}, complete], True)):
            summary = {"actions": [], "pending": [], "completed_rewards": {"gbot26": True}}
            activity.call = Mock(side_effect=replies)
            activity.recover(summary)
            self.assertEqual(summary["completed_rewards"], {"gbot26": True, "dxl26": expected})
        summary = {"actions": [], "pending": []}
        activity.call = Mock(side_effect=[partial, {"iRet": 0}, {}])
        with self.assertRaises(ActivityError):
            activity.recover(summary)
        self.assertNotIn("completed_rewards", summary)
