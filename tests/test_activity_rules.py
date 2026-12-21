"""自定义活动规则：请求解析、校验、存储与执行回归。"""
import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import activity_rules as rules
from activity_catalog import available_all_activities
from activity_config import default_config, load_config, save_config, validate_config
from activity_runner import run_activities
from activity_tasks import activity_task_rows


def sample_rule(rule_id="custom_abcdef1234", **overrides):
    rule = {
        "version": 1, "id": rule_id, "name": "测试活动",
        "url": "https://dnf.qq.com/cp/test/index.html",
        "start": "2026-12-01 00:00:00", "end": "2026-12-31 23:59:59",
        "steps": [{"name": "领奖", "kind": "http", "method": "POST",
                   "url": "https://apps.game.qq.com/foo/bar",
                   "bodyType": "json", "body": {"key": "value"}, "headers": {}}],
    }
    rule.update(overrides)
    return rule


class RuleAnalyzerTests(TestCase):
    def test_capture_ams_step_without_secrets(self):
        url = "https://comm.ams.game.qq.com/ams/ame/amesvr?ameVersion=0.3&iActivityId=11117"
        post = "iActivityId=11117&iFlowId=96939&sServiceType=djc&xhr=1&g_tk=123&extra=abc"
        record = rules.analyze_request("POST", url, {"Referer": "https://daoju.qq.com/mall/judou.shtml"},
                                       post, "xhr")
        self.assertEqual(record["kind"], "ams")
        step = record["step"]
        self.assertEqual(step["endpoint"], "https://comm.ams.game.qq.com/ams/ame/amesvr")
        self.assertEqual(step["serviceType"], "djc")
        self.assertEqual(step["activityId"], "11117")
        self.assertEqual(step["flowId"], "96939")
        self.assertEqual(step["extra"], {"extra": "abc"})
        self.assertNotIn("g_tk", step["extra"])
        self.assertNotIn("xhr", step["extra"])
        self.assertTrue(rules.validate_rule(rules.build_rule("采集", "https://dnf.qq.com/cp/a/", [record])))

    def test_capture_ide_and_skip_description_request(self):
        url = "https://comm.ams.game.qq.com/ide/?iChartId=643228&iSubChartId=643228&sIdeToken=tok123"
        post = "iChartId=643228&sIdeToken=tok123&gift=true"
        record = rules.analyze_request("POST", url, {"Referer": "https://dnf.qq.com/cp/a/"}, post, "xhr")
        self.assertEqual(record["kind"], "ide")
        self.assertEqual(record["step"]["chartId"], "643228")
        self.assertEqual(record["step"]["subChartId"], "643228")
        self.assertEqual(record["step"]["token"], "tok123")
        self.assertEqual(record["step"]["extra"], {"gift": "true"})
        self.assertIsNone(rules.analyze_request(
            "GET", "https://comm.ams.game.qq.com/ide/page/59_25Jkod", {}, "", "xhr"))

    def test_capture_ceiba_and_generic_http(self):
        url = "https://agw.xinyue.qq.com/amp2.WPESrv/WPEIndex?actId=15488&flowId=130233"
        post = json.dumps({"biz_id": "tgclub", "act_id": "15488", "flow_id": "130233", "data": "{}"})
        record = rules.analyze_request("POST", url, {"Content-Type": "application/json"}, post, "xhr")
        self.assertEqual(record["kind"], "ceiba")
        self.assertEqual(record["step"]["bizId"], "tgclub")
        self.assertEqual(record["step"]["actId"], "15488")
        self.assertEqual(record["step"]["flowId"], "130233")

        url = "https://apps.game.qq.com/foo/bar?x=1"
        headers = {"Content-Type": "application/json", "Cookie": "skey=secret",
                   "T-ACCESS-TOKEN": "secret", "Referer": "https://dnf.qq.com/cp/a/",
                   "X-Requested-With": "XMLHttpRequest"}
        record = rules.analyze_request("POST", url, headers, '{"key":"value"}', "fetch")
        self.assertEqual(record["kind"], "http")
        step = record["step"]
        self.assertEqual(step["method"], "POST")
        self.assertEqual(step["bodyType"], "json")
        self.assertEqual(step["body"], {"key": "value"})
        self.assertNotIn("Cookie", step["headers"])
        self.assertNotIn("T-ACCESS-TOKEN", step["headers"])
        self.assertEqual(step["headers"]["X-Requested-With"], "XMLHttpRequest")
        # 查询串含凭证或非官方域名、静态资源均不采集。
        self.assertIsNone(rules.analyze_request(
            "GET", "https://apps.game.qq.com/foo?access_token=secret", {}, "", "xhr"))
        self.assertIsNone(rules.analyze_request(
            "POST", "https://evil.example.com/ams/ame/amesvr?iActivityId=1&iFlowId=2", {}, "", "xhr"))
        self.assertIsNone(rules.analyze_request(
            "GET", "https://apps.game.qq.com/foo/bar", {}, "", "image"))


class RuleStoreTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_validation_rejects_credentials_and_bad_hosts(self):
        self.assertTrue(rules.validate_rule(sample_rule()))
        bad_cases = [
            sample_rule(url="https://evil.example.com/cp/"),
            sample_rule(steps=[{"name": "x", "kind": "http", "method": "GET",
                                "url": "http://apps.game.qq.com/a", "bodyType": "none"}]),
            sample_rule(steps=[{"name": "x", "kind": "ams", "activityId": "1", "flowId": "2",
                                "extra": {"access_token": "secret"}}]),
            sample_rule(steps=[{"name": "x", "kind": "http", "method": "GET",
                                "url": "https://apps.game.qq.com/a", "bodyType": "none",
                                "headers": {"Cookie": "a=b"}}]),
            sample_rule(steps=[]),
            sample_rule(id="bad-id"),
            sample_rule(start="2026-12-31 00:00:00", end="2026-12-01 00:00:00"),
        ]
        for bad in bad_cases:
            with self.assertRaises(ValueError):
                rules.validate_rule(bad)

    def test_save_load_export_import_roundtrip(self):
        saved = rules.save_rule(sample_rule(), self.root)
        self.assertEqual(rules.load_rules(self.root)[saved["id"]], saved)
        export = self.root / "export.json"
        rules.export_rule_file(saved, export)
        other = self.root / "other"
        imported = rules.import_rule_file(export, other)
        self.assertEqual(imported["id"], saved["id"])
        # 相同 id 再次导入不会覆盖，而是生成新 id。
        duplicate = rules.import_rule_file(export, other)
        self.assertNotEqual(duplicate["id"], saved["id"])
        self.assertEqual(len(rules.load_rules(other)), 2)
        self.assertTrue(rules.delete_rule(saved["id"], self.root))
        self.assertFalse(rules.delete_rule(saved["id"], self.root))

    def test_invalid_files_are_ignored_and_import_without_id_generates_one(self):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "broken.json").write_text("{", encoding="utf-8")
        (self.root / "evil.json").write_text(json.dumps(sample_rule(id="custom_evilid123")), encoding="utf-8")
        self.assertEqual(rules.load_rules(self.root), {})
        prepared = rules.prepare_import({"name": "无 id 规则", "url": "https://dnf.qq.com/cp/a/",
                                         "steps": sample_rule()["steps"]})
        self.assertRegex(prepared["id"], r"^custom_[a-z0-9]{10}$")
        with self.assertRaises(ValueError):
            rules.prepare_import({"name": "坏规则", "url": "https://evil.com/", "steps": []})


    def test_append_toggle_move_and_remove_steps(self):
        record = rules.analyze_request(
            "POST",
            "https://comm.ams.game.qq.com/ams/ame/amesvr?iActivityId=11117&iFlowId=96939",
            {"Referer": "https://daoju.qq.com/mall/judou.shtml"}, "", "xhr")
        rule = sample_rule()
        merged = rules.append_steps(rule, [record])
        self.assertEqual(len(merged["steps"]), 2)
        self.assertEqual(merged["steps"][1]["flowId"], "96939")
        # 重复追加同一请求会被拒绝，原规则保持不变。
        with self.assertRaises(rules.RuleError):
            rules.append_steps(merged, [record])
        self.assertEqual(len(rule["steps"]), 1)
        # 步骤启停、移动与删除。
        disabled = rules.toggle_step(merged, 1, False)
        self.assertFalse(disabled["steps"][1]["enabled"])
        with self.assertRaises(rules.RuleError):
            rules.toggle_step(rules.toggle_step(merged, 1, False), 0, False)
        moved = rules.move_step(merged, 1, -1)
        self.assertEqual([step["kind"] for step in moved["steps"]], ["ams", "http"])
        with self.assertRaises(rules.RuleError):
            rules.move_step(merged, 0, -1)
        removed = rules.remove_step(merged, 1)
        self.assertEqual(len(removed["steps"]), 1)
        with self.assertRaises(rules.RuleError):
            rules.remove_step(removed, 0)
        with self.assertRaises(rules.RuleError):
            rules.toggle_step(merged, 5, True)


class CustomActivityTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root / "account"
        self.directory.mkdir()
        self.session = {"uin": "123456", "userId": "123", "token": "offline", "sPartition": "43"}
        from desktop_storage import write_json
        write_json(self.directory / "session.json", self.session)
        self.web = "uin=o123456; acctype=qc; openid=mockid; access_token=offline; appid=1105742785"
        self.local = "uin=o123456; skey=legacy"
        self.rules_root = self.root / "rules"
        self.enterContext(patch.object(rules, "rules_directory", return_value=self.rules_root))
        self.enterContext(patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 18)))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.send = self.enterContext(patch("activity_http.ActivityHttp.request"))
        self.send.return_value = Mock(is_redirect=False, text='{"ret":0,"iRet":0}')

    def configure(self, rule, **overrides):
        rules.save_rule(rule, self.rules_root)
        config = {**default_config(self.web), "enabled": [rule["id"]], **overrides}
        save_config(self.directory, config)
        return rule

    def test_catalog_merges_custom_and_respects_dates(self):
        rule = self.configure(sample_rule())
        activities = available_all_activities(datetime(2026, 12, 18))
        self.assertEqual(activities[rule["id"]], (rule["name"], rule["end"], rule["url"]))
        self.assertNotIn(rule["id"], available_all_activities(datetime(2027, 1, 2)))
        self.assertEqual(validate_config({"enabled": [rule["id"]]})["enabled"], [rule["id"]])
        rows = activity_task_rows(load_config(self.directory), {})
        self.assertTrue(any(row[0] == "领奖" for row in rows))

    def test_run_all_step_kinds_and_inject_credentials(self):
        rule = sample_rule(steps=[
            {"name": "AMS", "kind": "ams", "serviceType": "dnf", "activityId": "643228",
             "flowId": "643238", "endpoint": rules.DEFAULT_ENDPOINTS["ams"], "extra": {"foo": "bar"}},
            {"name": "IDE", "kind": "ide", "chartId": "643228", "subChartId": "643228",
             "token": "tok", "endpoint": rules.DEFAULT_ENDPOINTS["ide"], "extra": {}},
            {"name": "Ceiba", "kind": "ceiba", "bizId": "tgclub", "actId": "15488",
             "flowId": "130233", "endpoint": rules.DEFAULT_ENDPOINTS["ceiba"], "extra": {}},
            {"name": "HTTP", "kind": "http", "method": "POST",
             "url": "https://apps.game.qq.com/foo/bar", "bodyType": "json",
             "body": {"key": "value"}, "headers": {"X-Requested-With": "XMLHttpRequest"}},
        ])
        self.configure(rule)
        with patch.object(rules, "rules_directory", return_value=self.rules_root):
            pass
        self.send.side_effect = [
            Mock(is_redirect=False, text='{"ret":0,"data":{"iRet":0}}'),
            Mock(is_redirect=False, text='{"ret":0,"jData":{"iRet":0}}'),
            Mock(is_redirect=False, text='{"ret":0,"data":{"iRet":0}}'),
            Mock(is_redirect=False, text='{"ret":0,"iRet":0}'),
        ]
        result = run_activities(self.directory)
        self.assertFalse(result["pending"], result["pending"])
        self.assertEqual(self.send.call_count, 4)
        ams, ide, ceiba, http = [call.kwargs for call in self.send.call_args_list]
        self.assertEqual(ams["params"]["iActivityId"], "643228")
        self.assertEqual(ams["data"]["iFlowId"], "643238")
        self.assertEqual(ams["data"]["foo"], "bar")
        self.assertEqual(ams["data"]["sArea"], "43")
        self.assertIn("openid=mockid", ams["headers"]["Cookie"])
        self.assertEqual(ide["data"]["iChartId"], "643228")
        self.assertEqual(ide["data"]["sIdeToken"], "tok")
        self.assertEqual(ide["data"]["needGopenid"], "1")
        self.assertEqual(ceiba["json"]["act_id"], "15488")
        self.assertEqual(ceiba["headers"]["T-OPENID"], "mockid")
        self.assertEqual(http["json"], {"key": "value"})
        self.assertEqual(http["headers"]["X-Requested-With"], "XMLHttpRequest")
        self.assertIn("access_token=offline", http["headers"]["Cookie"])
        self.assertNotIn("offline", str(result))
        self.assertEqual(result["activities"][0]["status"], "执行完成")

    def test_daoju_scope_and_read_only(self):
        rule = sample_rule(steps=[{"name": "聚豆", "kind": "ams", "serviceType": "djc",
                                   "activityId": "11117", "flowId": "96939",
                                   "endpoint": rules.DEFAULT_ENDPOINTS["ams"], "extra": {}}])
        self.configure(rule, daoju_cookie=self.local)
        self.send.return_value = Mock(is_redirect=False, text='{"ret":0,"flowRet":{"iRet":0}}')
        result = run_activities(self.directory, check_only=True)
        self.assertFalse(result["pending"])
        self.send.assert_not_called()
        result = run_activities(self.directory)
        self.assertFalse(result["pending"], result["pending"])
        call = self.send.call_args.kwargs
        self.assertEqual(call["headers"]["Cookie"], "uin=o123456; skey=legacy")
        self.assertIn("g_tk", call["data"])
        self.assertEqual(call["params"]["sServiceType"], "djc")
        # 缺少道聚城授权时只提示授权，不发起请求。
        save_config(self.directory, {**default_config(self.web), "enabled": [rule["id"]]})
        self.send.reset_mock()
        result = run_activities(self.directory)
        self.assertIn("道聚城授权", str(result["pending"]))
        self.send.assert_not_called()

    def test_error_redacts_secrets_and_stops_following_steps(self):
        rule = sample_rule(steps=[
            {"name": "第一步", "kind": "http", "method": "GET",
             "url": "https://apps.game.qq.com/foo/a", "bodyType": "none", "headers": {}},
            {"name": "第二步", "kind": "http", "method": "GET",
             "url": "https://apps.game.qq.com/foo/b", "bodyType": "none", "headers": {}},
        ])
        self.configure(rule)
        self.send.return_value = Mock(is_redirect=False, text='{"ret":-1,"msg":"失败 offline"}')
        result = run_activities(self.directory)
        self.assertEqual(self.send.call_count, 1)
        self.assertNotIn("offline", str(result))
        self.assertIn("[已隐藏]", str(result["pending"][0]))
        self.assertEqual(load_config(self.directory)["enabled"], [rule["id"]])

    def test_rate_limit_error_stops_activity(self):
        rule = sample_rule(steps=[
            {"name": "第一步", "kind": "http", "method": "GET",
             "url": "https://apps.game.qq.com/foo/a", "bodyType": "none", "headers": {}},
            {"name": "第二步", "kind": "http", "method": "GET",
             "url": "https://apps.game.qq.com/foo/b", "bodyType": "none", "headers": {}},
        ])
        self.configure(rule)
        self.send.return_value = Mock(is_redirect=False, text='{"ret":429,"msg":"稍后重试"}')
        result = run_activities(self.directory)
        self.assertEqual(self.send.call_count, 1)
        self.assertIn("429", str(result["pending"][0]))
