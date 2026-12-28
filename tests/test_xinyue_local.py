"""只用临时目录中的模拟账户验证心悦首次绑定和本机组队。"""
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import quote

import requests

from activity_config import default_config, save_config, validate_config
from activity_http import ActivityError
from activity_xinyue import _Xinyue, auto_team, ensure_team
from desktop_storage import write_json


def settings(qq, **overrides):
    cookie = f"uin=o{qq}; acctype=qc; openid=offline-{qq}; access_token=offline; appid=1105742785"
    return {**default_config(cookie), "enabled": ["xinyue"], **overrides}


def reply(**data):
    return Mock(is_redirect=False, text=json.dumps(data))


class XinyueBindingTests(TestCase):
    def setUp(self):
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.http = Mock()
        self.session = {"uin": "123456", "sPartition": "11", "sRoleId": "567",
                        "roleName": "测试角色", "serverName": "测试一区"}
        self.client = _Xinyue(self.http, self.session, settings("123456"))
        self.role = {"area_id": 11, "role_id": "567", "game_open_id": "123456"}
        self.verify = self.enterContext(patch("activity_xinyue.default_role", return_value={
            "sArea": "11", "sRoleId": "567", "sRoleName": quote("测试角色"), "sAreaName": quote("测试一区")}))
        self.empty = reply(ret=300015, roles=[])

    def test_first_bind_verifies_target_then_rechecks_even_on_timeout(self):
        for submit in (reply(ret=0), requests.Timeout()):
            self.http.request.reset_mock()
            self.http.request.side_effect = [self.empty, submit, reply(ret=0, roles=[self.role])]
            self.client.bind_info(allow_first=True)
            self.assertEqual(self.client.role, self.role)
            calls = self.http.request.call_args_list
            self.assertEqual([c.args[1].split("/")[-1] for c in calls], ["GetBindRole", "BindRole", "GetBindRole"])
            target = calls[1].kwargs["json"]["role"]
            self.assertEqual({key: target[key] for key in self.role}, self.role)
            self.assertEqual(base64.b64decode(target["role_name"]).decode(), self.session["roleName"])
            self.assertEqual(base64.b64decode(target["partition_name"]).decode(), self.session["serverName"])

    def test_read_only_missing_ambiguous_or_foreign_roles_never_bind(self):
        for response, allow in ((self.empty, False), (reply(ret=0, roles=[]), True),
                                (reply(ret=300015), True), (reply(ret=0, roles=[self.role, self.role]), True),
                                (reply(ret=0, roles=[{**self.role, "game_open_id": "999999"}]), True)):
            self.http.request.reset_mock()
            self.http.request.return_value = response
            with self.assertRaises(ActivityError):
                self.client.bind_info(allow_first=allow)
            self.assertEqual(self.http.request.call_count, 1)
        self.verify.assert_not_called()

    def test_existing_binding_is_kept(self):
        existing = {**self.role, "role_id": "777"}
        self.http.request.return_value = reply(ret=0, roles=[existing])
        self.client.bind_info(allow_first=True)
        self.assertEqual(self.client.role, existing)
        self.verify.assert_not_called()
        self.assertEqual(self.http.request.call_count, 1)

    def test_wrong_area_role_or_name_never_submitted(self):
        self.http.request.return_value = self.empty
        verified = self.verify.return_value
        for field in verified:
            self.http.request.reset_mock()
            self.verify.return_value = {**verified, field: "888"}
            with self.assertRaisesRegex(ActivityError, "不一致"):
                self.client.bind_info(allow_first=True)
            self.assertEqual(self.http.request.call_count, 1)

    def test_first_bind_unconfirmed_stops_without_retry(self):
        for response in (self.empty, reply(ret=0, roles=[{**self.role, "role_id": "999"}])):
            self.http.request.reset_mock()
            self.http.request.side_effect = [self.empty, reply(ret=0), response]
            with self.assertRaises(ActivityError):
                self.client.bind_info(allow_first=True)
            self.assertIsNone(self.client.role)
            self.assertEqual(self.http.request.call_count, 3)

    def test_rejected_bind_never_logs_private_response(self):
        self.http.request.side_effect = [self.empty, reply(ret=429, msg="123456 offline 测试角色")]
        with self.assertRaises(ActivityError) as error:
            self.client.bind_info(allow_first=True)
        self.assertEqual(error.exception.code, "429")
        for value in ("123456", "offline", "测试角色"):
            self.assertNotIn(value, str(error.exception))
        self.assertEqual(self.http.request.call_count, 2)


class XinyueLocalTeamTests(TestCase):
    def setUp(self):
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.accounts = []
        self.sizes = {}
        self.unbound = set()
        self.levels = {}
        self.lookups = []
        self.directory = self.add_user("123456")
        self.client = _Xinyue(Mock(), {"uin": "123456"}, settings("123456"))
        self.client.role = {"role_id": "567", "area_id": 11}
        self.join = self.enterContext(patch("activity_xinyue.ensure_team", return_value=2))
        self.enterContext(patch("activity_xinyue.ceiba_request", side_effect=self.query))

    def add_user(self, qq, size=0, **overrides):
        entry = {"id": f"{len(self.accounts) + 1:032x}"}
        self.accounts.append(entry)
        folder = self.root / "accounts" / entry["id"]
        write_json(self.root / "accounts.json", self.accounts)
        write_json(folder / "session.json", {"uin": qq})
        save_config(folder, settings(qq, **overrides))
        self.sizes[qq] = size
        return folder

    def query(self, http, key, values, flow, **kwargs):
        qq = values["uin"].lstrip("o0")
        self.lookups.append((qq, flow))
        if flow == "GetBindRole":
            if qq in self.unbound:
                return {"ret": 300015, "roles": []}
            return {"roles": [{"game_open_id": qq, "area_id": 11, "role_id": "567"}]}
        if flow == "131053":
            return {"value": self.levels.get(qq, 2)}
        self.assertEqual(flow, "131111")
        if isinstance(self.sizes[qq], Exception):
            raise self.sizes[qq]
        return {"num": self.sizes[qq]}

    def test_does_not_bind_unselected_account(self):
        self.add_user("210010")
        self.unbound.add("210010")
        self.add_user("210011", 1)
        with patch.object(_Xinyue, "_bind_first_role") as bind:
            self.assertEqual(auto_team(self.client, 0, settings("123456"), self.directory), 2)
            bind.assert_not_called()
        self.assertEqual(self.join.call_args.kwargs["partner"].qq, "210011")

    def test_fixed_partner_must_be_mutual_and_no_other_account_is_considered(self):
        self.add_user("210021", size=1)
        partner = self.add_user("210022")
        fixed = settings("123456", xinyue_partner=partner.name)
        save_config(self.directory, fixed)
        with self.assertRaisesRegex(ActivityError, "固定搭档"):
            auto_team(self.client, 0, fixed, self.directory)
        self.assertFalse(self.lookups)
        self.join.assert_not_called()
        save_config(partner, settings("210022", xinyue_partner=self.directory.name))
        self.assertEqual(auto_team(self.client, 0, fixed, self.directory), 2)
        self.assertEqual(self.join.call_args.kwargs["partner"].qq, "210022")
        self.assertFalse(any(qq == "210021" for qq, flow in self.lookups))
        self.sizes["210022"] = 2
        with self.assertRaisesRegex(ActivityError, "固定搭档"):
            auto_team(self.client, 0, fixed, self.directory)
        self.join.assert_called_once()

    def test_matching_does_not_take_someone_elses_fixed_partner(self):
        self.add_user("210023", size=1, xinyue_partner="f" * 32)
        self.add_user("210024")
        self.assertEqual(auto_team(self.client, 0, settings("123456"), self.directory), 2)
        self.assertEqual(self.join.call_args.kwargs["partner"].qq, "210024")
        self.assertFalse(any(qq == "210023" for qq, flow in self.lookups))

    def test_recheck_after_partner_query_blocks_switch_or_withdrawal_by_either_party(self):
        other = self.add_user("210025")
        original = settings("123456", xinyue_partner=other.name)
        partner = settings("210025", xinyue_partner=self.directory.name)
        for folder, current in ((self.directory, original), (other, partner)):
            for change in ({"xinyue_partner": "f" * 32}, {"xinyue_auto_team": False}, {"enabled": []}):
                save_config(self.directory, original)
                save_config(other, partner)

                def changed(candidate):
                    save_config(folder, {**current, **change})
                    return 0

                with patch.object(_Xinyue, "team_size", changed), self.assertRaisesRegex(ActivityError, "已变化"):
                    auto_team(self.client, 0, original, self.directory)
                self.join.assert_not_called()

    def test_candidate_disables_auto_team_while_verifying_role(self):
        folder = self.add_user("210026")
        self.unbound.add("210026")
        write_json(folder / "session.json", {"uin": "210026", "roleName": "甲", "serverName": "一区",
                                            "sPartition": "11", "sRoleId": "567"})
        self.client.request = Mock(return_value={"num": 0})

        def verify(*args):
            save_config(folder, settings("210026", xinyue_auto_team=False))
            return {"sRoleName": "甲", "sAreaName": "一区", "sRoleId": "567", "sArea": "11"}

        with patch("activity_xinyue.default_role", verify), self.assertRaisesRegex(ActivityError, "已变化"):
            auto_team(self.client, 0, settings("123456"), self.directory)
        self.assertNotIn(("210026", "BindRole"), self.lookups)
        self.join.assert_not_called()

    def test_fixed_change_before_create_or_join_never_submits_next_write(self):
        folder = self.add_user("210027")
        original = settings("123456", xinyue_partner=folder.name)
        partner = settings("210027", xinyue_partner=self.directory.name)
        save_config(folder, partner)
        self.join.side_effect = ensure_team
        for change_at, expected in (("131111", []), ("131114", ["131103"])):
            save_config(self.directory, original)
            writes = []
            def reply(http, key, values, flow, **kwargs):
                qq = values["uin"].lstrip("o0")
                if flow == change_at and (flow == "131114" or qq == self.client.qq):
                    save_config(self.directory, {**original, "xinyue_partner": ""})
                if flow == "131111" and writes and qq == self.client.qq:
                    return {"num": 1, "teamAllOpenId": qq}
                if flow == "131104":
                    return {"code": "DNF123456"}
                if flow == "131114":
                    return {"teamInfo": {"teamCode": "DNF123456", "teamLimit": 2, "teamMemberNum": 1}}
                if flow in ("131103", "131113"):
                    writes.append(flow)
                    return {"ret": 0}
                return self.query(http, key, values, flow, **kwargs)
            with patch("activity_xinyue.ceiba_request", side_effect=reply), self.assertRaisesRegex(ActivityError, "已变化"):
                auto_team(self.client, 0, original, self.directory)
            self.assertEqual(writes, expected)

    def test_non_account_directory_keeps_existing_no_local_team_behavior(self):
        for directory in (None, self.root):
            self.assertEqual(auto_team(self.client, 0, settings("123456"), directory), 0)
            with self.assertRaisesRegex(ActivityError, "固定搭档"):
                auto_team(self.client, 0, settings("123456", xinyue_partner="f" * 32), directory)
        self.join.assert_not_called()

    def test_only_selected_unbound_candidate_can_bind(self):
        self.add_user("210012")
        self.add_user("210013")
        self.unbound.update(("210012", "210013"))
        def bind(candidate, before_bind):
            before_bind()
            candidate.role = {"game_open_id": candidate.qq, "area_id": 11, "role_id": "567"}
        self.client.request = Mock(return_value={"num": 0})
        with patch.object(_Xinyue, "_bind_first_role", autospec=True, side_effect=bind) as submit:
            self.assertEqual(auto_team(self.client, 0, settings("123456"), self.directory), 2)
            submit.assert_called_once()
        self.assertEqual(self.join.call_args.kwargs["partner"].qq, "210012")

    def test_prefers_teammate_with_matching_escort_eligibility(self):
        self.add_user("210014")
        self.add_user("210015")
        self.levels["210015"] = 3
        self.assertEqual(auto_team(self.client, 0, settings("123456"), self.directory, level=4), 2)
        self.assertEqual(self.join.call_args.kwargs["partner"].qq, "210015")

    def test_prefers_single_over_earlier_empty_and_skips_disabled_candidates(self):
        self.add_user("123456")
        self.add_user("210000", enabled=[])
        self.add_user("210001", xinyue_auto_team=False)
        self.add_user("210002", xinyue_invitation="DNFabcdef")
        self.add_user("210003", web_cookie="")
        self.add_user("210004", 2)
        self.add_user("210005", 0)
        self.add_user("210006", 1)
        self.add_user("210007", 0)
        self.assertEqual(auto_team(self.client, 0, settings("123456"), self.directory), 2)
        self.assertEqual([qq for qq, flow in self.lookups if flow == "131111"], ["210004", "210005", "210006"])
        self.join.assert_called_once()
        self.assertEqual(self.join.call_args.kwargs["partner"].qq, "210006")
        self.assertEqual(self.join.call_args.kwargs["partner_size"], 1)

    def test_empty_candidate_fallback_and_existing_captain(self):
        self.add_user("220001", 1)
        self.add_user("220002", 0)
        self.add_user("220003", 0)
        self.assertEqual(auto_team(self.client, 1, settings("123456"), self.directory), 2)
        self.assertEqual(self.join.call_args.kwargs["partner"].qq, "220002")
        self.sizes["220001"] = 2
        self.assertEqual(auto_team(self.client, 0, settings("123456"), self.directory), 2)
        self.assertEqual(self.join.call_args.kwargs["partner"].qq, "220002")

    def test_invitation_precedes_local_search_and_switch_precedes_invitation(self):
        self.add_user("230001", 1)
        config = settings("123456", xinyue_invitation="DNFabc123")
        self.assertEqual(auto_team(self.client, 2, config, self.directory), 2)
        self.assertEqual(auto_team(self.client, 0, {**config, "xinyue_auto_team": False}, self.directory), 0)
        self.join.assert_not_called()
        self.assertEqual(auto_team(self.client, 0, config, self.directory), 2)
        self.join.assert_called_once_with(self.client, 0, invitation="DNFabc123")
        self.assertFalse(self.lookups)
        with self.assertRaises(ValueError):
            validate_config({**config, "xinyue_invitation": "bad!"})
        with self.assertRaises(ValueError):
            validate_config({**config, "xinyue_auto_team": "false"})

    def test_missing_status_skips_candidate_and_rate_limit_stops_search(self):
        self.add_user("240001", None)
        self.add_user("240002", 2)
        self.assertEqual(auto_team(self.client, 0, settings("123456"), self.directory), 0)
        self.add_user("240003", ActivityError("操作过于频繁", 429))
        self.add_user("240004", 1)
        with self.assertRaises(ActivityError):
            auto_team(self.client, 0, settings("123456"), self.directory)
        self.assertNotIn(("240004", "GetBindRole"), self.lookups)
        self.join.assert_not_called()
