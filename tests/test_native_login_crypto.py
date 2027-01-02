import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import native_client


class FakeResponse:
    def __init__(self, body):
        self._body = body
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._body


class FakeOpener:
    def __init__(self, body):
        self.request = None
        self.body = body

    def open(self, request, timeout=None):
        self.request = request
        return FakeResponse(self.body)


class NativeCryptoTests(unittest.TestCase):
    def test_xxtea_matches_app_protocol(self):
        self.assertEqual(native_client.API_TEA_KEY, b"502ccc35a0e27a28")
        encrypted = native_client.xxtea_encrypt(b"hello world")
        self.assertEqual(encrypted.hex(), "ed37cc1d1d41f7eecf268533739d1585")
        self.assertEqual(native_client.xxtea_decrypt(encrypted), b"hello world")
        for value in (b"", b"a", b"abc", b"abcd", bytes(range(64))):
            self.assertEqual(native_client.xxtea_decrypt(native_client.xxtea_encrypt(value)), value)
        self.assertEqual(native_client.xxtea_encrypt(b""), b"")

    def test_post_encrypted_sends_binary_tea_body_and_decrypts_response(self):
        body = json.dumps({"returnCode": 1004, "data": True}).encode()
        opener = FakeOpener(native_client.xxtea_encrypt(body))
        with patch.object(native_client, "_OPENER", opener), \
                patch.object(native_client, "gh_header", return_value="test-header"):
            reply = native_client.post("/moment/like", {"a": "b"}, auth=False, encrypted=True)
        self.assertEqual(reply, {"returnCode": 1004, "data": True})
        headers = {key.lower(): value for key, value in opener.request.headers.items()}
        self.assertEqual(headers["content-type"], "application/octet-stream")
        self.assertEqual(native_client.xxtea_decrypt(opener.request.data), b"a=b")
        self.assertEqual(opener.request.full_url, native_client.BASE + "/moment/like")

    def test_login_uses_encrypted_post_with_app_fields(self):
        from login_new_account import main

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            oauth = root / "qq_oauth.json"
            session = root / "session.json"
            oauth.write_text(json.dumps({
                "openid": "mock-openid",
                "access_token": "mock-access",
                "uin": "123456",
            }), encoding="utf-8")
            fake = Mock()
            fake._device_params.return_value = {
                "userId": "old-user", "token": "old-token",
                "cUin": "old-uin", "uin": "old-uin", "cGameId": "1006",
            }
            fake.post.return_value = {
                "returnCode": 0,
                "data": {"userId": 77, "uin": "123456", "token": "new-token", "userName": "离线"},
            }
            fake.chat_roles.return_value = []
            with patch("login_new_account.nc", fake), \
                    patch("login_new_account.OAUTH", str(oauth)), \
                    patch("login_new_account.SESS", str(session)), \
                    patch("sys.argv", ["login", "--dry-run"]), \
                    redirect_stdout(StringIO()):
                self.assertEqual(main(), 0)

        fake.post.assert_called_once()
        args, kwargs = fake.post.call_args
        self.assertEqual(args[0], "/user/login")
        params = args[1]
        self.assertEqual(params["loginType"], "qqConnect")
        self.assertEqual(params["keyType"], "0")
        self.assertEqual(params["appId"], "1105742785")
        self.assertEqual(params["appOpenid"], "mock-openid")
        self.assertEqual(params["openid"], "mock-openid")
        self.assertEqual(params["accessToken"], "mock-access")
        self.assertEqual(params["uin"], "123456")
        self.assertEqual(params["cUin"], "123456")
        self.assertNotIn("userId", params)
        self.assertNotIn("token", params)
        self.assertIs(kwargs["encrypted"], True)
        self.assertIs(kwargs["auth"], False)


if __name__ == "__main__":
    unittest.main()
