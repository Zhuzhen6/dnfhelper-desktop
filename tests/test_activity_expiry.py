"""只用模拟时钟和临时自定义规则验证跨期执行、选中账户缓存。"""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import activity_rules
from activity_custom import run_custom
from activity_http import ActivityError, ActivityHttp
from activity_tasks import activity_task_rows
from desktop_details import AccountDetails


def sample_rule(title="示例活动"):
    return {
        "id": "custom_aa0011", "version": 1, "name": title,
        "url": "https://dnf.qq.com/cp/test/", "start": "2027-01-06 17:00:00", "end": "2027-01-06 18:00:00",
        "steps": [{"name": name, "kind": "http", "method": "GET",
                   "url": "https://dnf.qq.com/cp/test/" + path, "headers": {}, "bodyType": "none"}
                  for name, path in (("第一步", "one"), ("第二步", "two"))],
    }


class ActivityExpiryTests(TestCase):
    def setUp(self):
        self.now = self.enterContext(patch("activity_catalog.beijing_now", return_value=datetime(2027, 1, 6, 18)))

    def execute(self):
        result = {"pending": [], "actions": []}
        with patch("activity_custom.CustomActivity.execute", return_value={}) as execute:
            run_custom(Mock(), sample_rule(), {"uin": "123456"}, {"web_cookie": "uin=o123456; skey=offline"},
                       result, check_only=False)
        return result, execute.call_count

    def test_pending_activity_has_expired_before_first_step(self):
        self.now.return_value = datetime(2027, 1, 6, 18, 0, 1)
        result, submitted = self.execute()
        self.assertEqual(submitted, 0)
        self.assertIn("已截止", result["pending"][0])

    def test_stops_when_deadline_passes_between_steps(self):
        self.now.side_effect = [datetime(2027, 1, 6, 18), datetime(2027, 1, 6, 18, 0, 1)]
        result, submitted = self.execute()
        self.assertEqual(submitted, 1)
        self.assertIn("第二步", result["pending"][0])

    def test_network_wait_crosses_deadline(self):
        client = ActivityHttp()
        self.addCleanup(client.session.close)
        client.deadline = sample_rule()["end"]
        client.last_request = 100
        def expire(_delay):
            self.now.return_value = datetime(2027, 1, 6, 18, 0, 1)

        with patch("activity_http.time.monotonic", return_value=101), patch("activity_http.time.sleep", side_effect=expire), \
                patch.object(client.session, "request") as send:
            with self.assertRaisesRegex(ActivityError, "未发送"):
                client.request("GET", sample_rule()["url"])
            send.assert_not_called()

    def test_edited_steps_do_not_reuse_old_results(self):
        rule = sample_rule()
        key = rule["id"]
        result = {"activity_tasks": {key: [{"action": "第一步", "result": "完成"}]},
                  "custom_plans": {key: ["第一步", "第二步"]}}
        config = {"enabled": [key], "lottery": True}
        self.assertEqual(activity_task_rows(config, result, {key: rule})[1][2], "完成")
        rule["steps"][0]["name"] = "新的步骤"
        self.assertEqual(activity_task_rows(config, result, {key: rule})[1][:3], ("新的步骤", "—", "待查询"))

    def test_visible_tasks_refresh_at_deadline_and_on_rule_edit(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("desktop_details.rules_directory", return_value=root))
        self.enterContext(patch("activity_rules.rules_directory", return_value=root))
        rule = activity_rules.save_rule(sample_rule())
        config = {"enabled": [rule["id"], "festival26"], "lottery": True}
        self.enterContext(patch("desktop_details.load_config", return_value=config))
        reads = self.enterContext(patch("desktop_details.read_account_snapshot", return_value=({}, {})))
        details = AccountDetails.__new__(AccountDetails)
        details.display_signature = None
        details.frame = Mock()
        details.identity = Mock()
        details.note = Mock()
        details.tasks = Mock()
        details.tasks.get_children.return_value = ()
        details.show({"name": "离线账户", "enabled": False}, root / "account")
        self.assertIn("示例活动", str(details.tasks.insert.call_args_list))
        self.assertIn("官网嘉年华盛典", str(details.tasks.insert.call_args_list))
        details.tasks.insert.reset_mock()
        for _ in range(3):
            details._check_activities()
        reads.assert_called_once()
        details.tasks.insert.assert_not_called()

        activity_rules.save_rule(sample_rule("新活动名称"))
        details._check_activities()
        self.assertIn("新活动名称", str(details.tasks.insert.call_args_list))
        self.assertEqual(reads.call_count, 2)
        details.tasks.insert.reset_mock()
        self.now.return_value = datetime(2027, 1, 6, 18, 0, 1)
        details._check_activities()
        self.assertEqual(reads.call_count, 3)
        details.tasks.insert.assert_not_called()
        details.show(None)
        details._check_activities()
        self.assertEqual(reads.call_count, 3)
