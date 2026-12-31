"""更新检查和下载仅使用模拟的发布信息、网络响应及临时文件。"""
import hashlib
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

import desktop_update as update
import desktop_update_dialog as dialog


EXE = b"MZ-test"
DIGEST = hashlib.sha256(EXE).hexdigest()
TAG = "v9.8.7"
URL = f"{update.RELEASES_URL}/download/{TAG}/DNFHelperDesktop.exe"
NEW_URL = f"{update.RELEASES_URL}/download/{TAG}/DNF%E5%8A%A9%E6%89%8B.exe"


def response(content=b"", status=200, **headers):
    result = requests.Response()
    result.status_code = status
    result.headers.update(headers)
    result._content = content
    result._content_consumed = True
    return result


class DownloadTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.asset = {"name": "DNFHelperDesktop.exe", "size": len(EXE),
                      "digest": "sha256:" + DIGEST, "browser_download_url": URL}
        self.release = {"tag_name": TAG, "assets": [self.asset]}

    @patch("requests.get")
    def test_accelerated_first(self, get):
        get.return_value = response(EXE)
        report = Mock()
        path = update.download_release(self.release, self.folder, report=report)
        self.assertEqual(path.read_bytes(), EXE)
        self.assertEqual(get.call_args.args[0], "https://gh-proxy.com/" + URL)
        self.assertEqual(get.call_count, 1)
        report.assert_called_with("加速下载", 100)

    @patch("requests.get")
    def test_prefer_chinese_exe_and_encode_download_url(self, get):
        for url in (NEW_URL, f"{update.RELEASES_URL}/download/{TAG}/DNF助手.exe"):
            with self.subTest(url=url):
                current = dict(self.asset, name="DNF助手.exe", browser_download_url=url)
                release = {"tag_name": TAG, "assets": [self.asset, current]}
                get.side_effect = [requests.Timeout(), response(EXE)]
                path = update.download_release(release, self.folder)
                self.assertEqual(path.read_bytes(), EXE)
                self.assertEqual([c.args[0] for c in get.call_args_list], [update.DOWNLOAD_PROXY + NEW_URL, NEW_URL])
                get.reset_mock()

    @patch("requests.get")
    def test_new_exe_must_have_unique_matching_official_url(self, get):
        current = dict(self.asset, name="DNF助手.exe", browser_download_url=NEW_URL)
        for assets in ([current, current], [dict(current, browser_download_url=URL), self.asset],
                       [dict(current, browser_download_url=NEW_URL + "?other")], [dict(current, name="DNF.exe")]):
            with self.assertRaises(ValueError):
                update.download_release({"tag_name": TAG, "assets": assets}, self.folder)
        get.assert_not_called()

    @patch("requests.head")
    @patch("requests.get")
    def test_page_uses_unique_checksum_for_selected_exe(self, get, head):
        old = f"{'0' * 64}  DNFHelperDesktop.exe\r\n"
        new = f"{DIGEST} *DNF助手.exe\r\n"
        get.return_value = response((old + new).encode())
        head.return_value = response(**{"Content-Length": str(len(EXE))})
        asset = update.page_asset(TAG)
        self.assertEqual(asset["digest"], "sha256:" + DIGEST)
        self.assertEqual(asset["browser_download_url"], NEW_URL)
        get.return_value = response((old + new + new).encode())
        with self.assertRaises(ValueError):
            update.page_asset(TAG)
        head.assert_called_once()

    @patch("requests.get")
    def test_network_or_hash_failure_retries_same_official_asset(self, get):
        for failure in (requests.Timeout(), response(b"MZ-fake")):
            with self.subTest(failure=failure):
                get.reset_mock()
                get.side_effect = [failure, response(EXE)]
                result = update.download_release(self.release, self.folder)
                self.assertEqual(result.read_bytes(), EXE)
                self.assertEqual([call.args[0] for call in get.call_args_list], [update.DOWNLOAD_PROXY + URL, URL])

    @patch("requests.get")
    def test_switch_to_direct_discards_partial_file(self, get):
        data = EXE * 20000
        self.asset.update(size=len(data), digest="sha256:" + hashlib.sha256(data).hexdigest())
        get.side_effect = [response(b"x" * len(data)), response(data)]
        direct = threading.Event()
        def switch(label, percent):
            if label == update.PROXY_LABEL and percent:
                direct.set()
        result = update.download_release(self.release, self.folder, report=switch, skip_proxy=direct)
        self.assertTrue(direct.is_set())
        self.assertEqual(result.read_bytes(), data)
        self.assertEqual(get.call_args.args[0], URL)

    @patch("desktop_update.gitee_repository", return_value="team/repo")
    @patch("requests.get")
    def test_gitee_and_github_share_manifest_checksum(self, get, repository):
        manifest_url = "https://gitee.com/team/repo/releases/file.exe"
        self.release["source"] = "gitee"
        self.asset["browser_download_url"] = manifest_url
        get.side_effect = [requests.Timeout(), response(b"MZ-fake"), response(EXE)]
        result = update.download_release(self.release, self.folder)
        self.assertEqual(result.read_bytes(), EXE)
        self.assertEqual([call.args[0] for call in get.call_args_list],
                         [update.DOWNLOAD_PROXY + URL, manifest_url, URL])

    @patch("requests.get")
    def test_reject_bad_files_on_both_routes(self, get):
        for data in (b"MZ", EXE + b"x", b"MZ-fake", b"invalid"):
            with self.subTest(data=data):
                if data == b"invalid":
                    self.asset["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
                get.side_effect = [response(data), response(data)]
                with self.assertRaises(ValueError):
                    update.download_release(self.release, self.folder)
                self.assertFalse(list(self.folder.iterdir()))

    @patch("requests.get")
    def test_bad_metadata_never_downloads(self, get):
        for key, value in (("browser_download_url", "https://example.org/file.exe"),
                           ("digest", None), ("size", 201 * 1024 * 1024)):
            with patch.dict(self.asset, {key: value}), self.assertRaises(ValueError):
                update.download_release(self.release, self.folder)
        get.assert_not_called()

    @patch("requests.get")
    def test_cancel_removes_file_without_fallback(self, get):
        stop = threading.Event()
        get.return_value = response(EXE)
        result = update.download_release(self.release, self.folder, cancelled=stop,
                                         report=lambda label, percent: stop.set() if percent else None)
        self.assertIsNone(result)
        self.assertFalse(list(self.folder.iterdir()))
        self.assertEqual(get.call_count, 1)

    @patch("desktop_update.gitee_repository", return_value="")
    @patch("requests.head")
    @patch("requests.get")
    def test_rate_limit_uses_github_tag_then_official_checksum(self, get, head, repository):
        checksum = f"{DIGEST}  DNFHelperDesktop.exe\r\n".encode()
        get.side_effect = [response(status=403), response(checksum), response(EXE)]
        head.side_effect = [response(status=302, Location=f"{update.RELEASES_URL}/tag/{TAG}"),
                            response(**{"Content-Length": str(len(EXE))})]
        release = update.latest_release()
        self.assertEqual(release["tag_name"], TAG)
        self.assertEqual(get.call_count, 1)
        path = update.download_release(release, self.folder)
        self.assertEqual(path.read_bytes(), EXE)
        self.assertEqual(get.call_args_list[1].args[0], f"{update.RELEASES_URL}/download/{TAG}/SHA256SUMS.txt")
        self.assertEqual(head.call_args.args[0], URL)
        self.assertEqual(get.call_args.args[0], update.DOWNLOAD_PROXY + URL)

    @patch("desktop_update.gitee_repository", return_value="")
    @patch("desktop_update.github_release", side_effect=requests.Timeout)
    @patch("requests.head")
    def test_reject_foreign_or_preview_redirect(self, head, api, repository):
        for location in ("https://example.org/tag/v9.0.0", f"{update.RELEASES_URL}/tag/v9.0.0-rc"):
            head.return_value = response(status=302, Location=location)
            with self.assertRaises(ValueError):
                update.latest_release()


class StartupTests(unittest.TestCase):
    @patch("desktop_update_dialog.show_update_dialog")
    @patch("desktop_update_dialog._background")
    def test_only_newer_release_opens_once(self, background, show):
        for kind, result, closing, expected in [
            ("release", {"tag_name": TAG}, False, True),
            ("release", {"tag_name": "v" + update.VERSION}, False, False),
            ("release", {"tag_name": "v0.0.1"}, False, False),
            ("error", "断网", False, False),
            ("release", {"tag_name": TAG}, True, False),
        ]:
            with self.subTest(result=result, closing=closing):
                app = SimpleNamespace(root=Mock(), closing=False)
                background.reset_mock()
                show.reset_mock()
                dialog.check_on_startup(app)
                dialog.check_on_startup(app)
                background.assert_called_once_with(app.startup_check, "release", dialog.latest_release)
                app.startup_check.put((kind, result))
                app.closing = closing
                app.root.after.call_args.args[1]()
                dialog.check_on_startup(app)
                self.assertEqual(background.call_count, 1)
                if expected:
                    show.assert_called_once_with(app, result)
                else:
                    show.assert_not_called()
