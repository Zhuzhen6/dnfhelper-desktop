"""模拟心悦双号队伍变更及单账号受邀入队。"""
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from activity_config import save_config
from activity_http import ActivityError
from activity_runner import run_activities
from activity_xinyue import _Xinyue, ensure_team, team_code_valid
from desktop_storage import write_json


class XinyueTeamTests(TestCase):
    def setUp(self):
        self.first = self.client("123456")
        self.second = self.client("654321")
        self.code = "DNF0123456789ABCxyz"
        self.members = []
        self.writes = []
        self.timeout = ""
        self.expired = False

    def client(self, qq):
        http = Mock()
        http.request.side_effect = lambda *args, **kwargs: self.reply(qq, *args, **kwargs)
        cookie = f"uin=o{qq}; acctype=qc; openid=test-{qq}; access_token=offline; appid=1105742785"
        client = _Xinyue(http, {"uin": qq}, {"web_cookie": cookie})
        client.bind_info()
        return client

    def reply(self, qq, method, url, *, headers, **kwargs):
        self.assertEqual(method, "POST")
        self.assertTrue(url.startswith("https://agw.xinyue.qq.com/"))
        self.assertEqual(headers["T-OPENID"], "test-" + qq)
        if url.endswith("/GetBindRole"):
            role = {"role_id": "123", "area_id": 1, "game_open_id": qq,
                    "role_name": base64.urlsafe_b64encode("测试角色".encode()).decode()}
            return Mock(is_redirect=False, text=json.dumps({"ret": 0, "roles": [role]}))
        body = kwargs["json"]
        self.assertEqual(body["role"]["game_open_id"], qq)
        flow = body["flow_id"]
        data = json.loads(body["data"])
        result = {"ret": 0}
        if flow == "131111":
            members = self.members if qq in self.members else []
            result.update(num=len(members), teamAllOpenId=",".join(members))
        elif flow == "131104":
            result.update(code=self.code)
        elif flow == "131114":
            self.assertEqual(data["teamCode"], self.code)
            result.update(teamInfo={"teamCode": self.code, "teamLimit": 2,
                                    "teamMemberNum": 2 if self.expired else len(self.members)})
        elif flow == "131103":
            self.assertEqual(data["team_name"], "测试角色")
            self.assertFalse(self.members)
            self.writes.append((flow, qq))
            self.members.append(qq)
        elif flow == "131113":
            self.assertEqual(data["invitationCode"], self.code)
            self.assertEqual(len(self.members), 1)
            self.writes.append((flow, qq))
            self.members.append(qq)
        else:
            self.fail(f"组队时出现额外请求 {flow}")
        if self.timeout == flow:
            raise requests.Timeout()
        return Mock(is_redirect=False, text=json.dumps({"ret": 0, "data": json.dumps(result)}))

    def test_create_join_recheck_even_on_timeout(self):
        for timeout in ("", "131103", "131113"):
            with self.subTest(timeout=timeout):
                self.timeout = timeout
                self.members.clear()
                self.writes.clear()
                self.assertEqual(ensure_team(self.first, 0, partner=self.second), 2)
                self.assertEqual(self.writes, [("131103", self.first.qq), ("131113", self.second.qq)])

    def test_independent_pro_runs_auto_team_once_without_ticket_or_escort(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.enterContext(patch("activity_rules.rules_directory", return_value=root / "rules"))
        accounts = []
        directories = []
        for client in (self.first, self.second):
            folder = root / "accounts" / f"{len(accounts) + 1:032x}"
            directories.append(folder)
            accounts.append({"id": folder.name})
            write_json(folder / "session.json", {"uin": client.qq, "userId": client.qq, "token": "offline"})
            save_config(folder, {"web_cookie": client.cookie, "enabled": ["xinyue"], "xinyue_auto_team": True})
        write_json(root / "accounts.json", accounts)
        benefits = []

        def respond(method, url, *, headers, **kwargs):
            qq = headers["T-OPENID"].removeprefix("test-")
            self.assertIn(qq, (self.first.qq, self.second.qq))
            flow = kwargs["json"].get("flow_id")
            if flow == "131053":
                data = {"value": 2}
            elif flow in ("131049", "131050", "131051"):
                data = {"remain": 5}
            elif flow in ("130233", "131143"):
                benefits.append((flow, qq))
                data = {}
            else:
                # 已有模拟服务只接受查角色和组队请求，领取会员礼包、运镖或用券均会失败。
                return self.reply(qq, method, url, headers=headers, **kwargs)
            return Mock(is_redirect=False, text=json.dumps({"ret": 0, "data": {"ret": 0, **data}}))

        self.enterContext(patch("activity_http.ActivityHttp.request", side_effect=respond))
        for folder in directories:
            result = run_activities(folder, only="xinyue")
            self.assertEqual(result["pending"], [])
            self.assertEqual(result["xinyue_team_size"], 2)
            records = result["activity_tasks"]["xinyue"]
            self.assertTrue(any("游戏家 PRO" in row["action"] and row["result"] == "跳过" for row in records))
            self.assertEqual(self.writes, [("131103", self.first.qq), ("131113", self.second.qq)])
        self.assertCountEqual(benefits, [(flow, client.qq) for flow in ("130233", "131143")
                                         for client in (self.first, self.second)])

    def test_use_existing_team_in_either_direction(self):
        for leader, other in ((self.first, self.second), (self.second, self.first)):
            self.members = [leader.qq]
            self.writes.clear()
            size = self.first.team_size()
            self.assertEqual(ensure_team(self.first, size, partner=self.second, partner_size=1 - size), 2)
            self.assertEqual(self.writes, [("131113", other.qq)])

    def test_validated_invitation_only(self):
        for bad in ("", None, "123", "https://invalid.example/", self.code + " "):
            self.assertFalse(team_code_valid(bad))
            with self.assertRaises(ActivityError):
                ensure_team(self.first, 0, invitation=bad)
        self.members = ["990099"]
        self.expired = True
        with self.assertRaises(ActivityError):
            ensure_team(self.first, 0, invitation=self.code)
        self.assertFalse(self.writes)
        self.expired = False
        self.assertEqual(ensure_team(self.first, 0, invitation=self.code), 2)
        self.assertEqual(self.writes, [("131113", self.first.qq)])

    def test_ambiguous_or_changed_team_never_writes(self):
        self.members = [self.second.qq, "990099"]
        with self.assertRaises(ActivityError):
            ensure_team(self.first, 0, partner=self.second)
        with self.assertRaises(ActivityError):
            ensure_team(self.first, 0, partner=self.second, partner_size=0)
        with self.assertRaises(ActivityError):
            ensure_team(self.first, 0, partner=self.first)
        with self.assertRaises(ActivityError):
            ensure_team(self.first, 1, invitation=self.code)
        with self.assertRaises(ActivityError):
            ensure_team(self.first, 1, partner=self.second, partner_size=1)
        self.assertFalse(self.writes)

    def test_join_timeout_without_confirmation_stops(self):
        self.members = [self.second.qq]
        def reply(*args, **kwargs):
            if kwargs["json"]["flow_id"] == "131113":
                self.writes.append(("131113", self.first.qq))
                raise requests.Timeout()
            return self.reply(self.first.qq, *args, **kwargs)
        self.first.http.request.side_effect = reply
        with self.assertRaises(ActivityError):
            ensure_team(self.first, 0, partner=self.second)
        self.assertEqual(self.writes, [("131113", self.first.qq)])

    def test_mismatched_members_or_code_fail_after_submission(self):
        self.members = [self.second.qq]

        def reply(*args, **kwargs):
            flow = kwargs["json"]["flow_id"]
            if flow == "131111" and self.writes:
                data = {"num": 2, "list": [{"uid": self.first.qq}, {"uid": "881188"}]}
                return Mock(is_redirect=False, text=json.dumps({"ret": 0, "data": data}))
            return self.reply(self.first.qq, *args, **kwargs)

        self.first.http.request.side_effect = reply
        with self.assertRaisesRegex(ActivityError, "指定搭档不符"):
            ensure_team(self.first, 0, partner=self.second)
        self.assertEqual(self.writes, [("131113", self.first.qq)])
