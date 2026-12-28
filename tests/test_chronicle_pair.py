"""编年史本机搭档自动配对仅使用临时账户。"""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from activity_chronicle import (auto_pair_chronicle, current_partner_status, pair_local_chronicle_accounts,
                                read_partner_status, refresh_partner_status)
from activity_config import save_config
from activity_http import ActivityError
from desktop_storage import read_json, write_json


class ChroniclePairTests(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.now = self.enterContext(patch("activity_chronicle.beijing_now", return_value=datetime(2026, 12, 28)))
        self.index = []
        self.partners, self.queries, self.bindings = {}, [], []
        self.bind_both = True
        self.first = self.add("100001", "11")

    def add(self, qq, user, **changes):
        entry = {"id": f"{len(self.index) + 1:032x}", "name": f"离线{len(self.index) + 1}"}
        self.index.append(entry)
        write_json(self.directory / "accounts.json", self.index)
        folder = self.directory / "accounts" / entry["id"]
        write_json(folder / "session.json", {"uin": qq, "userId": user, "token": "offline"})
        save_config(folder, {"enabled": ["chronicle"], **changes})
        return folder

    def call(self, method, path, extra=None, *, session):
        self.assertEqual(method, "POST")
        user = session["userId"]
        if path.endswith("/bindUserPartner"):
            partner = extra["pUserId"]
            self.assertEqual(extra["isBind"], "1")
            self.bindings.append((user, partner))
            if self.bind_both:
                self.partners.update({user: partner, partner: user})
            raise TimeoutError("offline")
        self.assertTrue(path.endswith("/getusertasklist"))
        self.queries.append(user)
        partner = self.partners.get(user, "")
        if isinstance(partner, Exception):
            raise partner
        return {"data": {"hasPartner": bool(partner), "pUserId": partner}}

    def run_pair(self, directory):
        return auto_pair_chronicle(directory, self.call, read_json(directory / "session.json"))

    def test_pair_only_one_and_no_duplicate_when_partner_runs(self):
        second = self.add("100002", "22")
        self.add("100003", "33")
        self.assertEqual(self.run_pair(self.first), "22")
        self.assertEqual(self.queries[-2:], ["11", "22"])
        self.assertEqual(self.run_pair(second), "11")
        self.assertEqual(self.bindings, [("11", "22")])
        for folder in (self.first, second):
            status = read_partner_status(folder)
            self.assertTrue(current_partner_status(status, read_json(folder / "session.json"), "2026-12"))
        self.assertNotIn("33", self.queries)

    def test_existing_and_opted_out_accounts_keep_status(self):
        self.add("100002", "22")
        self.partners["11"] = "external"
        self.assertEqual(self.run_pair(self.first), "external")
        self.partners.clear()
        for options in ({"enabled": []}, {"chronicle_auto_pair": False}):
            save_config(self.first, options)
            self.assertEqual(self.run_pair(self.first), "")
        self.assertNotIn("22", self.queries)
        self.assertFalse(self.bindings)

    def test_skips_duplicates_disabled_failed_or_busy_candidates(self):
        self.add("o0100001", "22")
        self.add("100003", "11")
        self.add("100004", "44", enabled=[])
        self.add("100005", "55", chronicle_auto_pair=False)
        self.add("100006", "66")
        self.add("100007", "77")
        self.partners.update({"66": "existing", "77": ActivityError("未登录")})
        self.assertEqual(self.run_pair(self.first), "")
        self.assertEqual(self.queries, ["11", "66", "77"])
        self.assertFalse(self.bindings)

    def test_unconfirmed_write_blocks_resubmission_from_either_side_until_next_day(self):
        self.bind_both = False
        second = self.add("100002", "22")
        with self.assertRaisesRegex(ActivityError, "未能确认双方"):
            self.run_pair(self.first)
        self.assertEqual(self.queries[-2:], ["11", "22"])
        refresh_partner_status(second, self.call, read_json(second / "session.json"))
        for folder in (self.first, second):
            with self.assertRaisesRegex(ActivityError, "今日已提交"):
                self.run_pair(folder)
        self.assertEqual(self.bindings, [("11", "22")])
        self.now.return_value = datetime(2026, 12, 29)
        self.bind_both = True
        self.assertEqual(self.run_pair(self.first), "22")

    def test_month_change_rechecks_both_and_allows_new_pair(self):
        second = self.add("100002", "22")
        self.assertEqual(self.run_pair(self.first), "22")
        self.partners.clear()
        self.now.return_value = datetime(2027, 1, 1)
        self.assertEqual(self.run_pair(second), "11")
        self.assertEqual(self.bindings, [("11", "22"), ("22", "11")])
        self.assertEqual(read_partner_status(second)["month"], "2027-01")

    def test_rate_limit_stops_search_and_preserves_others(self):
        self.add("100002", "22")
        self.add("100003", "33")
        self.partners["22"] = ActivityError("频繁", 429)
        with self.assertRaises(ActivityError):
            self.run_pair(self.first)
        self.assertNotIn("33", self.queries)
        self.assertFalse(self.bindings)

    def test_manual_pair_all_still_uses_two_sided_verification(self):
        self.add("100002", "22")
        self.add("100003", "33")
        self.add("100004", "44")
        self.assertEqual(pair_local_chronicle_accounts(self.directory, self.call), 0)
        self.assertEqual(self.bindings, [("11", "22"), ("33", "44")])
