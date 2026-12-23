from __future__ import annotations

import base64
import contextlib
import io
import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parents[1]
QINGLONG_DIR = ROOT / "qinglong"
if str(QINGLONG_DIR) not in sys.path:
    sys.path.insert(0, str(QINGLONG_DIR))

import byd_daily_sign as bs

SUPER_ID = "123456789012345678"


def build_script(account: dict | None = None) -> bs.Script:
    return bs.Script(account or {"super_id": SUPER_ID, "name": "测试账号"})


def seal_json(key: bytes, payload: dict) -> str:
    iv = b"\x01" * 12
    ciphertext = AESGCM(key).encrypt(iv, json.dumps(payload).encode("utf-8"), None)
    return base64.b64encode(iv + ciphertext).decode("ascii")


def calendar(day: str, signed: bool) -> dict:
    return {
        "today": day,
        "durationDays": 3 if signed else 2,
        "todayIntegral": 1 if signed else 0,
        "calendar": [
            [
                {"sign_date": "2026-12-18", "is_sign": True, "integral": 1},
                {"sign_date": day, "is_sign": signed, "integral": 1 if signed else 0},
            ]
        ],
    }


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return self._payload


class BydCryptoHelpersTests(unittest.TestCase):
    def test_encrypted_info_roundtrip_and_random_iv(self):
        script = build_script()
        first = script.client.make_encrypted_info()
        second = script.client.make_encrypted_info()
        self.assertNotEqual(first, second)

        key = base64.b64decode(bs.DEFAULT_COMMUNITY_AES_KEY)
        raw = base64.b64decode(first)
        plain = AESGCM(key).decrypt(raw[:12], raw[12:], None)
        self.assertEqual(plain.decode("utf-8"), SUPER_ID)

    def test_encrypted_info_does_not_contain_plain_super_id(self):
        script = build_script()
        info = script.client.make_encrypted_info()
        self.assertNotIn(SUPER_ID, info)
        headers = script.client._base_headers("dummy-token")
        self.assertNotIn(SUPER_ID, json.dumps(headers))

    def test_calendar_helpers_flatten_and_find(self):
        cal = [
            [{"sign_date": "2026-12-18", "is_sign": True}, "noise"],
            [{"sign_date": "2026-12-19", "is_sign": False}],
        ]
        self.assertEqual(len(bs.iter_calendar_cells(cal)), 2)
        cell = bs.find_calendar_cell(cal, "2026-12-19")
        self.assertIsNotNone(cell)
        self.assertFalse(bs.as_bool(cell["is_sign"]))
        self.assertIsNone(bs.find_calendar_cell(cal, "2026-12-20"))
        self.assertIsNone(bs.find_calendar_cell(None, "2026-12-19"))

    def test_as_int_and_as_bool(self):
        self.assertEqual(bs.as_int("200"), 200)
        self.assertIsNone(bs.as_int(True))
        self.assertIsNone(bs.as_int("abc"))
        self.assertTrue(bs.as_bool("true"))
        self.assertFalse(bs.as_bool("false"))
        self.assertFalse(bs.as_bool(None))

    def test_decode_encrypted_response(self):
        script = build_script()
        key = b"\x02" * 32
        script.client._payload_cipher = AESGCM(key)
        response = FakeResponse(
            {"encryptedData": seal_json(key, {"ret": 200, "data": {}})}
        )
        self.assertEqual(script.client._decode_response(response)["ret"], 200)

        broken = FakeResponse({"encryptedData": base64.b64encode(b"x" * 40).decode()})
        with self.assertRaises(bs.ApiError):
            script.client._decode_response(broken)


class BydProtocolTests(unittest.TestCase):
    def test_post_business_encrypts_payload_and_retries_on_expired_token(self):
        script = build_script()
        client = script.client
        keys = [b"\x01" * 32, b"\x02" * 32]
        issued: list[bytes] = []

        def fake_start_session():
            index = len(issued)
            key = keys[index]
            issued.append(key)
            client._token = f"token-{index + 1}"
            client._payload_cipher = AESGCM(key)
            client._token_expire_at = time.time() + 1800

        captured: list[dict] = []

        def fake_post(url, headers=None, data=None, timeout=None):
            captured.append({"url": url, "headers": headers, "body": json.loads(data)})
            current_key = issued[-1]
            if len(captured) == 1:
                return FakeResponse(
                    {
                        "encryptedData": seal_json(
                            current_key, {"ret": 4010, "msg": "token expired"}
                        )
                    }
                )
            return FakeResponse(
                {
                    "encryptedData": seal_json(
                        current_key,
                        {"ret": 200, "data": calendar("2026-12-19", True)},
                    )
                }
            )

        session = MagicMock()
        session.post.side_effect = fake_post
        client.session = session

        with patch.object(client, "_start_session", side_effect=fake_start_session):
            data = client.get_sign_calendar()

        self.assertEqual(data["today"], "2026-12-19")
        self.assertEqual(len(issued), 2)
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0]["headers"]["x-h5-token"], "token-1")
        self.assertEqual(captured[1]["headers"]["x-h5-token"], "token-2")
        self.assertTrue(
            captured[0]["url"].endswith(
                "/dynasty/commonUc/activity/sign/getSignCalendar"
            )
        )

        # 用第一次的会话密钥解密请求体，确认协议字段与 encryptedInfo 正确
        first_body = base64.b64decode(captured[0]["body"]["encryptedData"])
        plaintext = AESGCM(keys[0]).decrypt(first_body[:12], first_body[12:], None)
        outer = json.loads(plaintext)
        self.assertEqual(outer["needLogin"], 1)
        client_info = json.loads(outer["originClientInfo"])
        self.assertEqual(client_info["appChannel"], "99")
        info_raw = base64.b64decode(client_info["encryptedInfo"])
        info_key = base64.b64decode(bs.DEFAULT_COMMUNITY_AES_KEY)
        decrypted_info = AESGCM(info_key).decrypt(info_raw[:12], info_raw[12:], None)
        self.assertEqual(decrypted_info.decode("utf-8"), SUPER_ID)


class BydScriptFlowTests(unittest.TestCase):
    def setUp(self):
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    @patch.object(bs.notify, "send")
    def test_already_signed_skips_sign_in(self, mock_notify):
        script = build_script()
        client = MagicMock()
        client.get_sign_calendar.return_value = calendar("2026-12-19", True)
        script.client = client

        self.assertTrue(script.run())
        client.sign_in.assert_not_called()
        mock_notify.assert_not_called()

    @patch.object(bs.notify, "send")
    def test_signs_then_verifies_calendar(self, mock_notify):
        script = build_script()
        client = MagicMock()
        client.get_sign_calendar.side_effect = [
            calendar("2026-12-19", False),
            calendar("2026-12-19", True),
        ]
        client.sign_in.return_value = {
            "duplicate": False,
            "integral": 2,
            "durationDays": 4,
        }
        script.client = client

        self.assertTrue(script.run())
        client.sign_in.assert_called_once_with()
        self.assertEqual(client.get_sign_calendar.call_count, 2)
        mock_notify.assert_not_called()
        content = self.output.getvalue()
        self.assertIn("签到成功", content)
        self.assertIn("获得 2 积分", content)

    @patch.object(bs.notify, "send")
    def test_duplicate_response_counts_as_success(self, mock_notify):
        script = build_script()
        client = MagicMock()
        client.get_sign_calendar.side_effect = [
            calendar("2026-12-19", False),
            calendar("2026-12-19", True),
        ]
        client.sign_in.return_value = {
            "duplicate": True,
            "integral": 1,
            "durationDays": 3,
        }
        script.client = client

        self.assertTrue(script.run())
        mock_notify.assert_not_called()
        self.assertIn("重复签到", self.output.getvalue())

    @patch.object(bs.notify, "send")
    def test_fails_when_verification_calendar_still_unsigned(self, _mock_notify):
        script = build_script()
        client = MagicMock()
        client.get_sign_calendar.side_effect = [
            calendar("2026-12-19", False),
            calendar("2026-12-19", False),
        ]
        client.sign_in.return_value = {
            "duplicate": False,
            "integral": 1,
            "durationDays": 1,
        }
        script.client = client

        self.assertFalse(script.run())
        self.assertIn("未确认", script.last_error or "")

    @patch.object(bs.notify, "send")
    def test_api_error_marks_failure(self, _mock_notify):
        script = build_script()
        client = MagicMock()
        client.get_sign_calendar.side_effect = bs.ApiError(
            "查询签到日历失败：用户未登录", 401
        )
        script.client = client

        self.assertFalse(script.run())
        self.assertIn("用户未登录", script.last_error or "")

    def test_invalid_super_id_rejected(self):
        with self.assertRaises(ValueError):
            bs.Script({"super_id": ""})
        with self.assertRaises(ValueError):
            bs.Script({"super_id": "abc def"})


if __name__ == "__main__":
    unittest.main()
