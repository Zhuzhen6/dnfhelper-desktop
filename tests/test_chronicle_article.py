"""编年史 043，只用模拟菜单、图文、动态和任务进度。"""
import importlib
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError

from chronicle_article import load_article
from activity_runner import run_activities
from desktop_storage import write_json


def ok(**data):
    return {"returnCode": 0, "result": "0", "data": data}


class ChronicleArticleTests(TestCase):
    def setUp(self):
        self.enterContext(patch("time.sleep"))
        self.pc, self.nc = Mock(), Mock()
        self.enterContext(patch.dict(sys.modules, {"peak_client": self.pc, "native_client": self.nc}))
        sys.modules.pop("daily", None)
        self.daily = importlib.import_module("daily")
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.pc.call.return_value = ok()
        self.pc.claim_basic_all.return_value = {"code": 200, "sendNum": 0}
        self.pc.claim_task.return_value = {"returnCode": 0, "result": 0, "data": 10}
        self.nc.browse_one_moment.return_value = {"hottopiclist": 0, "detail": 0}
        menu = [{"type": 10002, "btnGameId": game, "buttonId": button}
                for game, button in [(20014, 55), (0, 0), (10014, 99)]]
        self.settings = ok(games=[{"id": "1006", "menuInfo": json.dumps(menu)}])
        self.channels = [{"type": "text", "channelId": 33, "protocolType": 0, "additionalChan": "19"},
                         {"type": "text", "channelId": 44, "protocolType": "2"}]
        self.config = ok(channels=[{"gameId": 20014, "type": "text", "channelId": 11},
                                   {"gameId": 10014, "channelId": 22, "subChannels": self.channels}])
        item = {"sTitle": "端游资讯", "iInfoId": 123, "gameId": "10014", "sInfoType": "info"}
        invalid = [{"sIsVideo": 1}, {"sIsRedirect": True}, {"gameId": "20014"}, {"moment": {"id": 2}},
                   {"buttonInfo": "推广"}, {"sInfoType": "kolUser"}, {"iInfoId": "a"}]
        self.feed = ok(list=[{**item, **change} for change in invalid] + [item])
        self.article = ok(**item, sContent="<head><style>secret</style></head><h2>端游资讯</h2>"
                          "<script>secret</script><p>新\n活动\x00 https://example.com/private 123456789</p>"
                          + "正文" * 100 + "原文结尾")
        self.nc._full_post.side_effect = [self.settings, self.config, self.feed, self.article]

    def run_daily(self, initial=0, statuses=(2,), check=False):
        task = {"mActionId": "043", "mStatus": initial, "name": "浏览1篇内容"}
        with patch("daily.merged_tasks", return_value=[task]), patch("daily.wait_status", side_effect=statuses):
            return self.daily.run(check_only=check)

    def test_real_article_is_read_once_and_only_short_plain_excerpt_is_printed(self):
        summary = self.run_daily()
        self.assertEqual(summary["receipts"], ["编年史任务 浏览1篇内容"])
        self.assertNotIn("新 活动", str(summary))
        log = self.output.getvalue()
        self.assertIn("《端游资讯》 新 活动", log)
        for hidden in ("原文结尾", "secret", "https", "123456789", "\x00", "<script>"):
            self.assertNotIn(hidden, log)
        requests = self.nc._full_post.call_args_list
        self.assertEqual([r.args[0] for r in requests],
                         ["/game/setting", "/game/newsconfig", "/game/listinfov2", "/game/detailinfov2"])
        self.assertEqual(requests[1].args[1]["buttonId"], "99")
        self.assertEqual(requests[2].args[1]["protocolType"], "2")
        self.assertEqual(requests[3].args[1], dict(gameId="10014", type="44", pos1="0", pos2="1", pos="8",
                                                 iInfoId="123", apiVersion="1", algoType="", recommendId="", taskId=""))
        self.pc.claim_task.assert_called_once_with("043")
        self.nc.browse_one_moment.assert_not_called()
        self.pc.report_action.assert_not_called()

    def test_normal_channel_and_limits(self):
        self.nc._full_post.side_effect = [self.settings, self.config, ok(list=[]), self.feed, self.article]
        self.assertEqual(len(load_article(self.nc._full_post)[1]), 48)
        self.assertEqual(self.nc._full_post.call_args_list[3].args[1],
                         dict(gameId="10014", type="33", page="1", pos1="0", pos="0",
                              parentType="22", chanType="text", additionalChan="19"))
        self.channels.extend(dict(type="text", channelId=i) for i in range(45, 60))
        post = Mock(side_effect=[self.settings, self.config] + [ok(list=[])] * 3)
        self.assertIsNone(load_article(post))
        self.assertEqual(post.call_count, 5)

    def test_no_read_in_check_only_or_when_already_complete_or_unknown(self):
        self.run_daily(check=True)
        self.run_daily(initial=1)
        for initial in (-1, None, False, 2.1):
            self.assertTrue(self.run_daily(initial=initial)["pending"])
        self.pc.claim_task.assert_not_called()
        self.run_daily(initial="2")
        self.pc.claim_task.assert_called_once_with("043")
        self.nc._full_post.assert_not_called()
        self.nc.browse_one_moment.assert_not_called()

    def test_invalid_content_and_network_errors_use_original_moment_without_raw_error(self):
        invalid = [{**self.article, "result": 1}, {**self.article, "returnCode": -1},
                   ok(**{**self.article["data"], "iInfoId": 321}),
                   ok(**{**self.article["data"], "sContent": "<style>secret</style>"}),
                   TimeoutError("secret")]
        for bad in invalid:
            self.nc._full_post.side_effect = [self.settings, self.config, self.feed, bad]
            result = self.run_daily()
            self.assertFalse(result["pending"])
            self.assertNotIn("secret", str(result))
        self.assertNotIn("secret", self.output.getvalue())
        self.assertEqual(self.nc.browse_one_moment.call_count, len(invalid))
        self.assertEqual(self.pc.claim_task.call_args_list, [call("043")] * len(invalid))

    def test_only_pending_status_after_article_triggers_moment_and_recheck(self):
        for status in (1, -9, ValueError("secret")):
            self.nc._full_post.side_effect = [self.settings, self.config, self.feed, self.article]
            summary = self.run_daily(statuses=[status])
            self.assertEqual(bool(summary["pending"]), status != 1)
            self.assertNotIn("secret", str(summary))
        self.nc.browse_one_moment.assert_not_called()
        self.nc._full_post.side_effect = [self.settings, self.config, self.feed, self.article]
        self.assertTrue(self.run_daily(statuses=[0, 0])["pending"])
        self.nc.browse_one_moment.assert_called_once()
        self.pc.claim_task.assert_not_called()

    def test_unconfirmed_claim_never_counts_as_exp_or_logs_raw_reply(self):
        for code in (0, 429):
            self.pc.claim_task.return_value = {"returnCode": code, "result": 0, "data": 0, "message": "private"}
            summary = self.run_daily(initial=2)
            self.assertFalse(summary.get("receipts"))
            self.assertTrue(summary["pending"])
            self.assertEqual(bool(summary.get("rate_limited")), code == 429)
            self.assertNotIn("private", str(summary))
        self.assertNotIn("private", self.output.getvalue())
        self.nc._full_post.assert_not_called()

    def test_auth_and_limits_stop_before_fallback_or_claim(self):
        for reply, flag in [({"returnCode": -30003}, "auth_expired"), ({"result": "99999"}, "rate_limited"),
                            (HTTPError("secret", 429, "secret", {}, None), "rate_limited")]:
            self.nc._full_post.side_effect = [reply]
            summary = self.run_daily()
            self.assertTrue(summary[flag])
            self.assertNotIn("secret", str(summary))
        self.nc._full_post.side_effect = [ok()]
        self.nc.circle_reco.return_value = {"returnCode": -30003}
        self.assertTrue(self.run_daily()["auth_expired"])
        self.nc.browse_one_moment.assert_not_called()
        self.pc.claim_task.assert_not_called()
        self.pc.claim_basic_all.assert_not_called()

    def test_rate_limit_preserves_preceding_receipt_and_stops_later_tasks(self):
        self.nc._full_post.side_effect = [{"returnCode": "429"}]
        tasks = [{"mActionId": "001", "mStatus": 2, "name": "签到"},
                 {"mActionId": "043", "mStatus": 0}, {"mActionId": "009", "mStatus": 2}]
        with patch("daily.merged_tasks", return_value=tasks):
            summary = self.daily.run()
        self.assertTrue(summary["rate_limited"])
        self.assertEqual(summary["receipts"], ["编年史任务 签到"])
        self.pc.claim_task.assert_called_once_with("001")

    def test_live_poll_exits_early_when_already_claimed_or_status_unknown(self):
        for state, expected in [(1, 1), (None, -1), (True, -1), (2.9, -1)]:
            with patch("daily.merged_tasks", return_value=[{"mActionId": "043", "mStatus": state}]) as read:
                self.assertEqual(self.daily.wait_status("043"), expected)
                read.assert_called_once()

    def test_desktop_preserves_receipts_and_stops_chronicle_on_article_auth_or_limit(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        write_json(directory / "session.json", dict(userId="100", uin="123456", token="offline"))
        self.enterContext(patch("activity_chronicle.auto_pair_chronicle"))
        extras = self.enterContext(patch("activity_chronicle.run_chronicle_extras"))
        self.enterContext(patch("activity_runner.load_rules", return_value={}))
        for code in ("429", "-30003"):
            self.nc._full_post.side_effect = [{"returnCode": code}]
            with patch("daily.merged_tasks", return_value=[{"mActionId": "001", "mStatus": 2, "name": "签到"},
                                                           {"mActionId": "043", "mStatus": 0}]) as query:
                result = run_activities(directory, only="chronicle")
            self.assertEqual(query.call_count, 2)
            self.assertEqual(result["receipts"], ["编年史任务 签到"])
            self.assertEqual(bool(result.get("auth_expired")), code == "-30003")
            self.assertFalse(result["recoverable"])
            self.assertTrue(result["pending"])
            extras.assert_not_called()
