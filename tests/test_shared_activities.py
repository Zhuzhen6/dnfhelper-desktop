"""全局配置、旧版本兼容及独立工作进程的离线回归。"""
import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from activity_catalog import default_activities
from activity_config import (SHARED_FIELDS, SHARED_FILE, SWITCHES, initial_selection, load_config,
                             load_shared_config, save_account_authorization, save_config,
                             save_daoju_authorization, save_shared_config, save_team_preferences)
from activity_http import ActivityError
from desktop_overview import reminders
from desktop_storage import read_json, write_json
from desktop_worker import run_worker


class SharedActivityTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("禁止联网")))
        self.clock = self.enterContext(patch("activity_catalog.beijing_now", return_value=datetime(2026, 12, 28)))
        self.accounts = [{"id": key * 32, "name": key} for key in "ab"]
        self.a, self.b = [self.root / "accounts" / a["id"] for a in self.accounts]
        self.shared = self.root / SHARED_FILE
        write_json(self.root / "accounts.json", self.accounts)
        for i, folder in enumerate((self.a, self.b)):
            write_json(folder / "session.json", {"uin": str(100001 + i), "userId": str(i), "token": "offline"})
        self.choices = {"enabled": ["dxl26"], "known": default_activities(), **dict.fromkeys(SWITCHES, False)}

    def test_default_selection_does_not_require_accounts_or_authorization(self):
        for accounts in ([], self.accounts):
            config = initial_selection(self.root, accounts)
            self.assertEqual(config["enabled"], default_activities())
            self.assertTrue(all(config[key] for key in SWITCHES))
            self.assertTrue(config["jianbao_share"])
            self.assertTrue(config["jianbao_like"])
        self.assertFalse(self.shared.exists())

    def test_legacy_share_option_preserves_activity_selection_and_draw(self):
        legacy = {key: value for key, value in self.choices.items() if key != "jianbao_share"}
        for enabled in (["jianbao26"], ["dxl26"], []):
            with self.subTest(enabled=enabled):
                old = {**legacy, "enabled": enabled}
                write_json(self.shared, old, secret=True)
                before = self.shared.read_bytes()
                self.assertEqual(initial_selection(self.root, self.accounts), {**old, "jianbao_share": True})
                self.assertTrue(load_config(self.a)["jianbao_share"])
                self.assertFalse(load_config(self.b)["jianbao_draw"])
                self.assertEqual(self.shared.read_bytes(), before)

    def test_missing_like_defaults_on_without_changing_existing_choices(self):
        for enabled in (["jianbao26"], ["dxl26"], []):
            with self.subTest(enabled=enabled):
                old = {**self.choices, "enabled": enabled}
                del old["jianbao_like"]
                write_json(self.shared, old, secret=True)
                before = self.shared.read_bytes()
                self.assertEqual(initial_selection(self.root, self.accounts), {**old, "jianbao_like": True})
                self.assertTrue(load_config(self.a)["jianbao_like"])
                self.assertEqual(load_config(self.b)["enabled"], enabled)
                self.assertEqual(self.shared.read_bytes(), before)

    def test_v050_cleared_list_stays_empty_without_rewriting_shared_file(self):
        old = {"enabled": [], "known": ["phone"], "lottery": False,
               "xinyue_auto_team": False, "chronicle_auto_pair": False}
        write_json(self.shared, old, secret=True)
        before = self.shared.read_bytes()
        self.assertEqual(load_config(self.a)["enabled"], [])
        self.assertIn("jianbao26", initial_selection(self.root, self.accounts)["known"])
        self.assertEqual(self.shared.read_bytes(), before)

    def test_v050_assistant_only_default_adds_jianbao_and_preserves_custom_choices(self):
        path = self.a / "activity_settings.json"
        old = {"version": 2, "known": [], "enabled": ["chronicle"], "web_cookie": ""}
        write_json(path, old)
        self.assertEqual(load_config(self.a)["enabled"], ["chronicle", "jianbao26"])
        self.assertEqual(read_json(path), old)
        for change in ({"enabled": []}, {"enabled": ["chronicle", "phone"]},
                       {"known": ["chronicle", "jianbao26"]}, {"web_cookie": "uin=o100001; skey=offline"},
                       {"jianbao_like": False}, {"jianbao_draw": True}, {"jianbao_share": False}):
            with self.subTest(change=change):
                settings = {**old, **change}
                write_json(path, settings)
                self.assertEqual(load_config(self.a)["enabled"], settings["enabled"])
        write_json(path, old)
        self.clock.return_value = datetime(2027, 1, 25)
        self.assertEqual(load_config(self.a)["enabled"], ["chronicle"])

    def test_jianbao_options_can_be_changed_independently_for_all_accounts(self):
        for like, share, draw in ((True, False, False), (False, True, False), (False, False, True)):
            save_shared_config(self.root, {**self.choices, "enabled": ["jianbao26"],
                                           "jianbao_like": like, "jianbao_share": share, "jianbao_draw": draw})
            for directory in (self.a, self.b, self.a.parent / ("c" * 32)):
                settings = load_config(directory)
                self.assertEqual((settings["jianbao_like"], settings["jianbao_share"], settings["jianbao_draw"]),
                                 (like, share, draw))

    def test_jianbao_renewal_stops_if_like_setting_changed_during_login(self):
        from desktop_worker import _renew_for_jianbao

        config = {**self.choices, "enabled": ["jianbao26"]}
        save_shared_config(self.root, config)

        def change_selection(directory, *, assistant_only):
            self.assertTrue(assistant_only)
            self.assertEqual(directory, self.a)
            save_shared_config(self.root, {**config, "jianbao_like": True})
            return 0

        with patch("desktop_login.run_login", side_effect=change_selection):
            with self.assertRaisesRegex(ActivityError, "鉴宝设置已变化"):
                _renew_for_jianbao(self.a)

    def test_legacy_preferences_preserved_until_first_save_regardless_of_order(self):
        save_config(self.a, {"known": ["phone", "forum"], "enabled": ["phone"], "lottery": False})
        save_config(self.b, {"known": ["phone"], "enabled": [], "chronicle_auto_pair": False})
        selection = initial_selection(self.root, self.accounts)
        self.assertEqual(selection, initial_selection(self.root, self.accounts[::-1]))
        self.assertEqual(set(selection["enabled"]), set(default_activities()) - {"phone", "forum"})
        self.assertFalse(selection["lottery"] or selection["chronicle_auto_pair"])
        self.assertEqual(load_config(self.a)["enabled"], ["phone"])
        self.assertEqual(load_config(self.b)["enabled"], [])
        self.assertIsNone(load_shared_config(self.root))

    def test_saving_one_file_covers_existing_and_new_accounts_without_copying_private_data(self):
        save_config(self.a, {"web_cookie": "uin=o100001; skey=offline", "xinyue_partner": self.b.name})
        save_config(self.b, {"daoju_cookie": "uin=o100002; skey=other", "xinyue_invitation": "DNFoffline"})
        write_json(self.b / "auto_rewards.json", {"own": True})
        originals = {p: p.read_bytes() for p in self.root.rglob("*.json")}
        save_shared_config(self.root, self.choices)
        self.assertEqual(read_json(self.shared), self.choices)
        self.assertEqual(set(self.root.rglob("*.json")), {*originals, self.shared})
        self.assertTrue(all(p.read_bytes() == data for p, data in originals.items()))
        for folder in (self.a, self.b, self.a.parent / ("c" * 32)):
            active = load_config(folder)
            self.assertEqual({k: active[k] for k in SHARED_FIELDS}, self.choices)
        self.assertEqual(load_config(self.a)["xinyue_partner"], self.b.name)
        self.assertEqual(load_config(self.b)["xinyue_invitation"], "DNFoffline")
        self.assertFalse(load_config(self.b)["web_cookie"])

    def test_reauthorization_and_partner_changes_do_not_reenable_cleared_items(self):
        save_shared_config(self.root, {**self.choices, "enabled": []})
        before = self.shared.read_bytes()
        save_account_authorization(self.a, "uin=o100001; skey=offline")
        save_daoju_authorization(self.b, "uin=o100002; skey=isolated")
        save_team_preferences(self.a, self.b.name, "")
        for account in (self.a, self.b):
            own = read_json(account / "activity_settings.json")
            self.assertFalse(set(SHARED_FIELDS).intersection(own))
            self.assertEqual(load_config(account)["enabled"], [])
        with self.assertRaises(ActivityError):
            save_account_authorization(self.b, "uin=o100001; skey=wrong")
        with self.assertRaises(ValueError):
            save_team_preferences(self.b, self.b.name, "")
        self.assertFalse(load_config(self.b)["xinyue_partner"])
        self.assertEqual(self.shared.read_bytes(), before)

    def test_malformed_selection_cannot_save_secrets_or_restore_defaults(self):
        save_shared_config(self.root, self.choices)
        for data in ({"web_cookie": "secret"}, {"enabled": ["forum", "forum"]},
                     {"xinyue_partner": self.a.name}, {"known": []}, {"lottery": "false"},
                     {"jianbao_share": 1}, {"jianbao_share": "false"},
                     {"jianbao_like": 1}, {"jianbao_like": "false"}, {"jianbao_like": None}):
            with self.assertRaises(ValueError):
                save_shared_config(self.root, {**self.choices, **data})
        self.assertEqual(load_shared_config(self.root), self.choices)
        write_json(self.shared, {"enabled": []})
        with self.assertRaises(ValueError):
            load_config(self.a)
        with self.assertRaises(ValueError):
            initial_selection(self.root, self.accounts)

    def test_shared_selection_handles_custom_rules_and_separate_profiles(self):
        custom = "custom_test01"
        choices = {**self.choices, "known": ["phone", custom], "enabled": [custom]}
        save_shared_config(self.root, choices)
        self.assertEqual(initial_selection(self.root, self.accounts), choices)
        self.assertEqual(load_config(self.b)["enabled"], [custom])
        self.assertEqual(load_config(self.root / "another" / "accounts" / self.a.name)["enabled"],
                         ["chronicle", "jianbao26"])

    def test_missing_grant_is_visible_and_does_not_rewrite_selection(self):
        save_shared_config(self.root, self.choices)
        session = read_json(self.b / "session.json")
        self.assertIn("官网未授权", reminders(self.b, session, {}, load_config(self.b)))
        with patch("activity_ide.IdeActivity.run") as submit:
            self.assertEqual(run_worker(self.b, "run:dxl26"), 1)
            submit.assert_not_called()
        self.assertIn("官网授权", (self.b / "current.log").read_text(encoding="utf-8"))
        self.assertEqual(load_config(self.b)["enabled"], ["dxl26"])

    def test_full_single_and_recovery_workers_follow_current_selection(self):
        for folder in (self.a, self.b):
            save_config(folder, {"enabled": ["forum"]})
        save_shared_config(self.root, {**self.choices, "enabled": ["daoju"]})
        with patch("activity_runner.run_benefits") as run, patch("desktop_worker._include_diamond"):
            self.assertEqual(run_worker(self.a, "run"), 0)
            self.assertEqual(run_worker(self.b, "run:daoju"), 0)
            self.assertEqual(run_worker(self.b, "run:forum"), 2)
            self.assertEqual([c.args[1] for c in run.call_args_list], ["daoju", "daoju"])
        write_json(self.b / "result.json", {"recoverable": ["daoju", "phone"], "recovery_day": "2026-12-28"})
        with patch("activity_runner._recover") as recover:
            self.assertEqual(run_worker(self.b, "recover"), 0)
            self.assertEqual([c.args[0] for c in recover.call_args_list], ["daoju"])

    def test_expired_selection_does_not_run_or_fall_back_to_other_activities(self):
        save_shared_config(self.root, self.choices)
        self.clock.return_value = datetime(2027, 1, 29)
        with patch("activity_ide.IdeActivity.run") as submit:
            self.assertEqual(run_worker(self.a, "run:dxl26"), 2)
            self.assertEqual(run_worker(self.b, "run"), 2)
            submit.assert_not_called()
