"""仅用虚构账户和临时目录验证角色选择、重复登录与账户隔离。"""
import json
from contextlib import nullcontext, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from desktop_roles import _choose, save_login_roles, show_roles, transfer_roles
from desktop_storage import read_json, write_json


class DesktopRoleTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict("os.environ", {"DNFHELPER_ACCOUNT_DIR": str(self.root)}))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        import login_new_account
        self.login = login_new_account
        self.directory = self.root / "first"
        self.session = {"uin": "123456", "token": "offline", "userId": "456"}
        self.a = {"roleName": "剑士", "serverName": "一区", "serverId": 11, "originalRoleId": 101,
                  "roleId": "8881", "level": 115, "isMainRole": True, "extra": "discarded"}
        self.b = {**self.a, "roleName": "法师", "serverName": "二区", "serverId": 22,
                  "roleId": "8882", "isMainRole": False}
        self.key = "22:101:8882"

    def update(self, raw_roles, directory=None):
        return save_login_roles(directory or self.directory, self.session.copy(), raw_roles, self.login.select_role)

    def test_incomplete_login_does_not_restart_scan_or_replace_saved_session(self):
        from desktop_login import LoginFlow

        original = self.update([self.a])
        target = self.directory / "session.json"
        oauth = self.directory / "qq_oauth.json"
        fake = Mock()
        fake._device_params.return_value = {}
        with patch.multiple(self.login, SESS=str(target), OAUTH=str(oauth), nc=fake), \
                patch("sys.argv", []), patch("qq_login.main", return_value=1) as fallback, \
                patch("desktop_login.check_website") as website:
            for data in (None, [], "private", {}, {"userId": 77, "uin": "123456", "token": " "},
                         [None], [{"token": "private"}], [{**self.session, "uin": "invalid"}], [self.session, {}],
                         [self.session, {**self.session, "uin": "654321"}]):
                flow = LoginFlow(self.directory)
                messages = []

                def render(web, title, message, image, retry):
                    if retry:
                        messages.append(message)
                        flow.closed.set()

                fake.post.return_value = {"returnCode": 0, "data": data}
                ticket = nullcontext(("offline", "mockid", Mock()))
                with self.subTest(data=data), patch("webview_dual.scan", return_value=ticket), \
                        redirect_stdout(StringIO()) as log:
                    flow.run(render)
                    self.assertIn("QQ 已授权", messages[-1])
                    if isinstance(data, list):
                        self.assertIn(f"列表 {len(data)} 条", log.getvalue())
                        if not data:
                            self.assertIn("空列表", messages[-1])
                        elif len(data) > 1:
                            self.assertIn("多条", messages[-1])
                            count = 2 if data[1] else 1
                            self.assertIn(f"含全部登录字段 {count} 条", log.getvalue())
                        else:
                            self.assertIn("不完整", messages[-1])
                    self.assertNotIn("private", log.getvalue())
                    self.assertNotIn("offline", log.getvalue())
                    self.assertNotIn("TypeError", log.getvalue())
                    self.assertNotEqual(flow.result, 0)
                    self.assertFalse(oauth.exists())
                    self.assertEqual(read_json(target), original)
            fallback.assert_not_called()
            website.assert_not_called()
            fake.use_auth.assert_not_called()

    def test_login_accepts_single_account_list_and_json_without_roles(self):
        fake = Mock()
        fake._device_params.return_value = {}
        fake.chat_roles.return_value = []
        oauth = self.directory / "qq_oauth.json"
        target = self.directory / "session.json"
        write_json(oauth, {"access_token": "offline", "openid": "mockid"})
        with patch.multiple(self.login, SESS=str(target), OAUTH=str(oauth), nc=fake), \
                patch("sys.argv", ["login"]):
            for data in (json.dumps(self.session), [self.session], json.dumps([self.session])):
                with self.subTest(data=data):
                    fake.post.return_value = {"returnCode": 0, "data": data}
                    self.assertEqual(self.login.main(), 0)
                    session = read_json(target)
                    self.assertEqual(session["uin"], self.session["uin"])
                    self.assertFalse(session["roleConfirmed"])

    def test_login_list_must_match_scan_when_qq_is_known(self):
        from activity_http import ActivityError

        self.assertEqual(self.login.login_data([self.session], expected_uin="o00123456"), self.session)
        with redirect_stdout(StringIO()) as log, self.assertRaisesRegex(ActivityError, "不一致"):
            self.login.login_data([self.session], expected_uin="654321")
        for private in ("123456", "654321", "offline"):
            self.assertNotIn(private, log.getvalue())

    def test_fourth_account_retries_empty_list_then_saves_one_result(self):
        from desktop_app import DesktopApp
        from desktop_login import LoginFlow

        accounts = [{"id": f"{i:032x}", "name": f"原账户{i}"} for i in range(3)]
        index = self.root / "accounts.json"
        write_json(index, accounts)
        previous = {}
        for i, account in enumerate(accounts):
            path = self.root / "accounts" / account["id"] / "session.json"
            write_json(path, {**self.session, "uin": str(600001 + i)})
            previous[path] = path.read_bytes()
        new = {"id": "a" * 32}
        directory = self.root / "accounts" / new["id"]
        target = directory / "session.json"
        flow = LoginFlow(directory)
        fake = Mock()
        fake._device_params.return_value = {}
        fake.post.side_effect = [{"returnCode": 0, "data": []}, {"returnCode": 0, "data": [self.session]}]
        fake.chat_roles.return_value = [self.a]
        errors = []

        def render(web, title, message, image, retry):
            if retry:
                errors.append(message)
                self.assertFalse(target.exists())
                self.assertEqual(read_json(index), accounts)
                if len(errors) == 1:
                    flow.retry.set()
                else:
                    flow.closed.set()

        with patch.multiple(self.login, SESS=str(target), OAUTH=str(directory / "qq_oauth.json"), nc=fake), \
                patch("sys.argv", []), patch("qq_login.main", return_value=1) as fallback, \
                patch("webview_dual.scan", side_effect=lambda *_: nullcontext(("offline", "mockid", Mock()))), \
                patch("desktop_login.check_website", return_value="已验证") as verify, \
                patch("desktop_login._confirm_credit", return_value="已跳过"):
            flow.run(render)
        self.assertEqual(len(errors), 1)
        self.assertIn("空列表", errors[0])
        self.assertEqual(flow.result, 0)
        fallback.assert_not_called()
        verify.assert_called_once()
        fake.chat_roles.assert_called_once()
        app = Mock(directory=self.root, accounts=accounts, adding_account=new, statuses={})
        app.account_path.return_value = directory
        self.assertIs(DesktopApp.finish_account_addition(app, new, True), new)
        self.assertEqual(read_json(index), [*accounts, new])
        self.assertEqual(read_json(target)["uin"], self.session["uin"])
        self.assertTrue(read_json(target)["roleConfirmed"])
        self.assertEqual({p: p.read_bytes() for p in previous}, previous)

    def test_login_saves_minimal_roles_separately_and_dry_run_never_writes(self):
        fake = Mock()
        fake.post.return_value = {"returnCode": 0, "data": self.session}
        fake.chat_roles.return_value = [self.b, self.a]
        fake._device_params.return_value = {}
        oauth = self.directory / "qq_oauth.json"
        target = self.directory / "session.json"
        write_json(oauth, {"access_token": "offline", "openid": "mockid"})
        with patch.multiple(self.login, SESS=str(target), OAUTH=str(oauth), nc=fake), \
                patch("desktop_roles.write_json", wraps=write_json) as write:
            with patch("sys.argv", ["login", "--dry-run"]):
                self.assertEqual(self.login.main(), 0)
                write.assert_not_called()
            with patch("sys.argv", ["login"]):
                self.assertEqual(self.login.main(), 0)
            self.assertEqual(write.call_count, 2)
            self.assertTrue(all(c.kwargs["secret"] for c in write.call_args_list))
        session = read_json(target)
        self.assertTrue(session["roleConfirmed"])
        self.assertEqual(session["uniqueRoleId"], "8881")
        self.assertEqual(session["sRoleId"], "101")
        self.assertNotIn("roles", session)
        self.assertNotIn("preferred", session)
        cache = read_json(self.directory / "roles.json")
        self.assertEqual(len(cache["roles"]), 2)
        for private in ("offline", "discarded", "mockid"):
            self.assertNotIn(private, str(cache))

    def test_rescan_preserves_preference_and_refreshes_names(self):
        self.update([self.a, self.b])
        _choose(self.directory, "123456", self.key)
        updated = self.update([{**self.b, "roleName": "新名字", "level": 119}, self.a])
        self.assertEqual(updated["roleName"], "新名字")
        self.assertEqual(updated["roleLevel"], "119")
        self.assertEqual(updated["sPartition"], "22")
        self.assertEqual(updated["uniqueRoleId"], "8882")
        self.assertTrue(updated["roleConfirmed"])

    def test_partial_or_duplicate_roster_keeps_valid_rows_without_auto_selecting(self):
        for rows in ([self.a, self.a, self.b], [None, self.b], [{"isMainRole": True}, self.b],
                     [{**self.a, "roleName": ""}, self.a, self.b]):
            updated = self.update(rows)
            self.assertFalse(updated["roleConfirmed"])
            self.assertEqual(updated["sRoleId"], "")
            cache = read_json(self.directory / "roles.json")
            self.assertEqual([row["roleName"] for row in cache["roles"]], ["法师"])
        self.assertTrue(_choose(self.directory, "123456", self.key)["roleConfirmed"])
        self.assertTrue(self.update([self.b, None])["roleConfirmed"])
        self.assertFalse(self.update([self.a, self.b, self.b])["roleConfirmed"])

    def test_missing_or_replaced_preferred_role_never_falls_back_to_main(self):
        self.update([self.a, self.b])
        _choose(self.directory, "123456", self.key)
        for roles in ([], [self.a], [self.a, {**self.b, "roleId": "9999"}]):
            updated = self.update(roles)
            self.assertFalse(updated["roleConfirmed"])
            self.assertFalse(updated["sRoleId"])
            self.assertFalse(updated["uniqueRoleId"])
            self.assertFalse(updated["sPartition"])
        with self.assertRaises(ValueError):
            _choose(self.directory, "123456", self.key)
        self.assertTrue(self.update([self.b])["roleConfirmed"])

    def test_account_merge_keeps_original_preference_and_new_login(self):
        self.update([self.a, self.b])
        _choose(self.directory, "123456", self.key)
        source = self.root / "new"
        self.session.update(token="new-login")
        self.update([self.a, self.b], source)
        updated = transfer_roles(source, self.directory)
        self.assertEqual(updated["token"], "new-login")
        self.assertEqual(updated["sPartition"], "22")
        self.assertEqual(updated["roleName"], "法师")
        self.update([self.a], source)
        self.assertFalse(transfer_roles(source, self.directory)["roleConfirmed"])

    def test_failed_role_merge_preserves_previous_chosen_session(self):
        from desktop_app import DesktopApp
        self.update([self.a, self.b])
        old = _choose(self.directory, "123456", self.key)
        self.session.update(token="new-login")
        source = self.root / "new"
        self.update([self.a, self.b], source)
        incoming = {"id": source.name}
        app = Mock(adding_account=incoming, accounts=[{"id": self.directory.name}], statuses={})
        app.account_path.return_value = source
        with patch("desktop_app.existing_account", return_value=self.directory), \
                patch("desktop_roles.write_json", side_effect=OSError):
            self.assertIsNone(DesktopApp.finish_account_addition(app, incoming, True))
        self.assertEqual(read_json(self.directory / "session.json"), old)
        self.assertEqual(read_json(self.directory / "roles.json")["preferred"], self.key)

    def test_duplicate_login_never_imports_another_qq(self):
        original = self.update([self.a, self.b])
        source = self.root / "new"
        self.session["uin"] = "654321"
        self.update([self.a, self.b], source)
        with self.assertRaisesRegex(ValueError, "账户不一致"):
            transfer_roles(source, self.directory)
        self.assertEqual(read_json(self.directory / "session.json"), original)

    def test_account_or_cached_owner_mismatch_never_overwrites_session(self):
        original = self.update([self.a, self.b])
        with self.assertRaises(ValueError):
            _choose(self.directory, "654321", self.key)
        with self.assertRaises(ValueError):
            self.update([{**self.a, "uin": "654321"}])
        write_json(self.directory / "roles.json", {"uin": "654321", "roles": []})
        with self.assertRaises(ValueError):
            _choose(self.directory, "123456", self.key)
        self.assertEqual(read_json(self.directory / "session.json"), original)

    def test_multiple_unmarked_roles_require_choice_and_old_cache_prompts_rescan(self):
        for main in (False, True):
            self.update([{**self.a, "isMainRole": main}, {**self.b, "isMainRole": main}])
            session = read_json(self.directory / "session.json")
            self.assertFalse(session["roleConfirmed"])
            for field in ("sRoleId", "uniqueRoleId", "sPartition", "roleName", "serverName"):
                self.assertEqual(session[field], "")
            self.assertEqual(len(read_json(self.directory / "roles.json")["roles"]), 2)
        self.assertEqual(_choose(self.directory, "123456", self.key)["uniqueRoleId"], "8882")
        other = self.root / "old"
        write_json(other / "session.json", self.session)
        with patch("desktop_roles.messagebox.showinfo") as prompt:
            show_roles(None, other, "离线", None)
            self.assertIn("扫码", prompt.call_args.args[1])
