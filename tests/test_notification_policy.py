from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qinglong"))

import hdl
import pixcake_daily_sign as pixcake
import upstream_change_monitor as monitor


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.send = self.enterContext(patch.object(hdl.notify, "send"))
        accounts = [
            {"username": name, "openId": "mock", "uid": "mock"} for name in "AB"
        ]
        self.enterContext(patch.dict(os.environ, {"hdl": json.dumps(accounts)}))

    def test_login_errors_are_not_sent_twice(self):
        with patch.object(hdl.HdlClient, "_post", return_value={"code": 0}):
            self.assertEqual(hdl.main(), 1)
        self.send.assert_called_once()
        body = self.send.call_args.args[1]
        self.assertIn("[A] 登录失败", body)
        self.assertIn("[B] 登录失败", body)

    @staticmethod
    def successful_run(days=1, total=9):
        expiry = datetime.now() + timedelta(days=days)
        return [
            {"code": 100000, "data": {"token": "test-token"}},
            {},
            {"code": "ok"},
            {
                "data": {
                    "total": total,
                    "expireDate": expiry.strftime("%Y-%m-%d %H:%M:%S"),
                }
            },
        ]

    def test_reminders_are_merged_even_if_another_account_fails(self):
        responses = self.successful_run() + [{"code": 0}]
        with patch.object(hdl.HdlClient, "_post", side_effect=responses):
            self.assertEqual(hdl.main(), 1)
        self.send.assert_called_once()
        body = self.send.call_args.args[1]
        self.assertIn("[A] 剩余 9 碎片", body)
        self.assertIn("[B] 登录失败", body)

    def test_expiry_reminders_share_a_single_notification(self):
        with patch.object(
            hdl.HdlClient, "_post", side_effect=self.successful_run() * 2
        ):
            self.assertEqual(hdl.main(), 0)
        self.send.assert_called_once()
        title, body = self.send.call_args.args
        self.assertIn("碎片到期提醒", title)
        self.assertIn("[A]", body)
        self.assertIn("[B]", body)

    def test_expired_or_empty_fragments_do_not_trigger_reminders(self):
        responses = self.successful_run(days=-1) + self.successful_run(total=0)
        with patch.object(hdl.HdlClient, "_post", side_effect=responses):
            self.assertEqual(hdl.main(), 0)
        self.send.assert_not_called()

    def test_pixcake_sign_and_already_signed_are_silent(self):
        accounts = [{"token": "a"}, {"token": "b"}]
        with (
            patch.dict(os.environ, {"pixcake_daily_sign": json.dumps(accounts)}),
            patch.object(
                pixcake.PixCakeSignClient,
                "get_task_list",
                side_effect=[
                    {"code": 0, "data": [{"type": 1, "is_finish": done}]}
                    for done in (True, False)
                ],
            ),
            patch.object(
                pixcake.PixCakeSignClient, "do_sign", return_value={"code": 0}
            ) as sign,
        ):
            self.assertEqual(pixcake.main(), 0)
        sign.assert_called_once()
        self.send.assert_not_called()


class UpstreamDownloadTests(unittest.TestCase):
    url = "https://raw.githubusercontent.com/example/repo/main/script.py"

    @patch.object(monitor.time, "sleep")
    def test_read_timeout_retries_download_only(self, sleep):
        session = MagicMock()
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.iter_content.return_value = [b"new data"]
        session.get.side_effect = [requests.ReadTimeout(), response]
        data, _ = monitor.fetch_upstream_content(self.url, session)
        self.assertEqual(data, b"new data")
        self.assertEqual(session.get.call_count, 2)
        sleep.assert_called_once()
        response.__exit__.assert_called_once()

    @patch.object(monitor.time, "sleep")
    def test_persistent_failure_is_not_silenced(self, sleep):
        session = MagicMock()
        session.get.side_effect = requests.ReadTimeout()
        with self.assertRaises(requests.ReadTimeout):
            monitor.fetch_upstream_content(self.url, session)
        self.assertEqual(session.get.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_http_errors_are_not_retried(self):
        session = MagicMock()
        session.get.return_value.__enter__.return_value.status_code = 403
        with self.assertRaisesRegex(RuntimeError, "403"):
            monitor.fetch_upstream_content(self.url, session)
        session.get.assert_called_once()
