from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "qinglong"))

import dji_bbs
import hdl


def response(*, payload=None, text=""):
    result = Mock()
    result.text = text
    result.json.return_value = payload
    return result


class DjiTests(unittest.TestCase):
    def setUp(self):
        self.script = dji_bbs.Script({"username": "tester", "cookie": "secret=1"})
        self.script.session = MagicMock()
        self.script.session.cookies.get.return_value = "csrf-token"

    def test_requests_have_a_timeout_and_check_http_status(self):
        reply = response()
        self.script.session.request.return_value = reply

        self.script._request("GET", "https://bbs.dji.com/")

        self.script.session.request.assert_called_once_with(
            "GET", "https://bbs.dji.com/", timeout=(10, 30)
        )
        reply.raise_for_status.assert_called_once_with()

    def test_cookie_string_is_loaded_into_cookie_jar(self):
        script = dji_bbs.Script(
            {"username": "tester", "cookie": "first=1; second=x=y; malformed"}
        )

        self.assertEqual(script.session.cookies.get("first", domain=".bbs.dji.com"), "1")
        self.assertEqual(
            script.session.cookies.get("second", domain=".bbs.dji.com"), "x=y"
        )
        self.assertIsNone(script.session.cookies.get("malformed"))

    def test_acw_sc_v2_cookie_matches_waf_challenge(self):
        challenge = (
            "<textarea id=\"renderData\">"
            "{\"l1\":\"var arg1='5c077cbebb7844ae4bc0234fa8855356d0d5ea109233092ea7';\"}"
            "</textarea><script>document.cookie='acw_sc__v2'</script>"
        )

        token = dji_bbs.acw_sc_v2_cookie(challenge)

        self.assertEqual(len(token), 61)
        self.assertTrue(
            token.startswith("1234cf0d46-ed53547885e7d160c7a404bbc4bf0ae82b55ca03")
        )

    def test_waf_challenge_is_solved_and_request_retried(self):
        challenge = response(
            text=(
                "var arg1='5c077cbebb7844ae4bc0234fa8855356d0d5ea109233092ea7';"
                " acw_sc__v2"
            )
        )
        real = response(text="已登录")
        self.script.session.request.side_effect = [challenge, real]

        result = self.script._request("GET", "https://bbs.dji.com/")

        self.assertIs(result, real)
        self.assertEqual(self.script.session.request.call_count, 2)
        cookie_args = self.script.session.cookies.set.call_args
        self.assertEqual(cookie_args.args[0], "acw_sc__v2")
        self.assertTrue(
            cookie_args.args[1].startswith(
                "1234cf0d46-ed53547885e7d160c7a404bbc4bf0ae82b55ca03"
            )
        )
        self.assertEqual(
            cookie_args.kwargs, {"domain": ".bbs.dji.com", "path": "/"}
        )
        real.raise_for_status.assert_called_once_with()

    def test_waf_challenge_still_present_is_a_failure(self):
        challenge = response(text="var arg1='5c077cbebb7844ae4bc0234fa8855356d0d5ea109233092ea7'; acw_sc__v2")
        self.script.session.request.side_effect = [challenge, challenge]

        with self.assertRaisesRegex(RuntimeError, "WAF"):
            self.script._request("GET", "https://bbs.dji.com/")

    def test_401_reports_expired_login(self):
        reply = response()
        reply.status_code = 401
        self.script.session.request.return_value = reply

        with self.assertRaisesRegex(RuntimeError, "登录状态已失效"):
            self.script._request(
                "GET", "https://bbs.dji.com/api/v2/home/paulsigns/user?device=desktop"
            )
        reply.raise_for_status.assert_not_called()

    def test_csrf_token_prefers_explicit_then_cookie(self):
        self.script.csrf_token = ""
        self.assertEqual(self.script._csrf_token(), "csrf-token")
        self.script.csrf_token = "explicit"
        self.assertEqual(self.script._csrf_token(), "explicit")

    def test_sign_success_accepts_common_and_already_signed_shapes(self):
        self.assertTrue(self.script._confirmed_success({"success": True}))
        self.assertTrue(self.script._confirmed_success({"success": "true"}))
        self.assertTrue(self.script._confirmed_success({"success": "1"}))
        self.assertFalse(
            self.script._confirmed_success(
                {"success": False, "message": "今天已经签到过了"},
                allow_already=True,
            )
        )
        self.assertFalse(
            self.script._confirmed_success(
                {"success": False, "message": "签到校验失败"},
                allow_already=True,
            )
        )
        self.assertFalse(
            self.script._confirmed_success(
                {"error": {"code": 10001, "message": "您今日已签到过啦"}},
                allow_already=True,
            )
        )
        self.assertTrue(
            self.script._confirmed_success({"data": {"success": True, "increased": 2}})
        )
        self.assertTrue(self.script._confirmed_success({"signed": True}))
        # 积分增长不是明确签到标记，应由 run 查询 signed 状态复核。
        self.assertFalse(
            self.script._confirmed_success({"code": 0, "data": {"increased": 2}})
        )

    def test_already_signed_skips_post_and_returns_true(self):
        # 开始先查询签到状态，已签到则直接返回 True，避免重复 POST 和奖励回复
        self.script.session.request.side_effect = [
            response(
                payload={"data": {"item": {"signed": True, "days": 808, "lasted": 1}}}
            ),
        ]
        self.assertTrue(self.script.run())
        self.assertEqual(self.script.session.request.call_count, 1)

    @patch("dji_bbs.time.sleep", return_value=None)
    def test_unsigned_sign_success(self, _sleep):
        # 未签到时执行原首页和 POST 流程
        def respond(_method, url, **_kwargs):
            if "/paulsigns/user" in url:
                return response(payload={"data": {"item": {"signed": False}}})
            if url == "https://bbs.dji.com/":
                return response(text="已登录")
            if "/paulsigns/sign" in url:
                return response(payload={"success": True, "increased": 2})
            if "/reply?" in url:
                return response(payload={"success": True})
            if url == "https://v1.jinrishici.com/all.txt":
                return response(text="山高水长")
            if "op=widthdraw" in url:
                return response(text="<span>未兑换：0分</span>")
            if "mod=dji_credit" in url:
                return response(payload={"data": {"dji_credit_rmb": 0}})
            return response(text="用户主页")

        self.script.session.request.side_effect = respond
        self.assertTrue(self.script.run())

    def test_unknown_post_recheck_success(self):
        # POST 响应不明确时查询状态复核，signed=true 则成功继续
        calls = []

        def respond(method, url, **_kwargs):
            calls.append((method, url))
            if "/paulsigns/user" in url:
                if len([c for c in calls if "/paulsigns/user" in c[1]]) == 1:
                    return response(payload={"data": {"item": {"signed": False}}})
                return response(payload={"data": {"item": {"signed": True}}})
            if url == "https://bbs.dji.com/":
                return response(text="已登录")
            if "/paulsigns/sign" in url:
                return response(payload={"code": 200})
            if "/reply?" in url:
                return response(payload={"success": True})
            if url == "https://v1.jinrishici.com/all.txt":
                return response(text="山高水长")
            if "op=widthdraw" in url:
                return response(text="<span>未兑换：0分</span>")
            if "mod=dji_credit" in url:
                return response(payload={"data": {"dji_credit_rmb": 0}})
            return response(text="用户主页")

        with patch("dji_bbs.time.sleep", return_value=None):
            self.script.session.request.side_effect = respond
            self.assertTrue(self.script.run())
        user_calls = [c for c in calls if "/paulsigns/user" in c[1]]
        self.assertEqual(len(user_calls), 2)

    def test_unknown_post_recheck_failure(self):
        # POST 响应不明确且复核 signed!=true 时明确失败
        self.script.session.request.side_effect = [
            response(payload={"data": {"item": {"signed": False}}}),
            response(text="已登录"),
            response(payload={"code": 200}),
            response(payload={"data": {"item": {"signed": False}}}),
        ]
        with self.assertRaisesRegex(RuntimeError, "签到失败"):
            self.script.run()
        self.assertEqual(self.script.session.request.call_count, 4)

    def test_unknown_post_recheck_http_or_json_error_fails(self):
        # 状态复核 HTTP 错误不得算成功
        err_reply = response()
        err_reply.raise_for_status.side_effect = requests.HTTPError("500 Server Error")
        self.script.session.request.side_effect = [
            response(payload={"data": {"item": {"signed": False}}}),
            response(text="已登录"),
            response(payload={"code": 200}),
            err_reply,
        ]
        with self.assertRaises(RuntimeError):
            self.script.run()

        # 状态复核 JSON 错误不得算成功
        res_invalid_json = Mock()
        res_invalid_json.text = "invalid json"
        res_invalid_json.json.side_effect = ValueError("invalid json")
        self.script.session.request.side_effect = [
            response(payload={"data": {"item": {"signed": False}}}),
            response(text="已登录"),
            response(payload={"code": 200}),
            res_invalid_json,
        ]
        with self.assertRaises(RuntimeError):
            self.script.run()

    def test_status_format_abnormal(self):
        # 状态格式异常不认作已签到
        self.assertFalse(self.script._is_signed({}))
        self.assertFalse(self.script._is_signed({"signed": False}))
        self.assertFalse(self.script._is_signed({"signed": "false"}))
        self.assertFalse(self.script._is_signed({"signed": 0}))
        self.assertFalse(self.script._is_signed({"code": 200}))
        self.assertFalse(self.script._is_signed({"code": 0}))
        self.assertFalse(self.script._is_signed({"code": False}))
        self.assertFalse(self.script._is_signed({"data": None}))
        self.assertFalse(self.script._is_signed({"data": {"item": None}}))
        self.assertFalse(
            self.script._is_signed({"data": {"item": {"signed": "invalid"}}})
        )
        self.assertFalse(self.script._is_signed("invalid"))

    def test_explicit_error_priority(self):
        # 明确 error 优先，即使含有 code: 200 也不误判为成功，不调用复核
        self.script.session.request.side_effect = [
            response(payload={"data": {"item": {"signed": False}}}),
            response(text="已登录"),
            response(
                payload={"code": 200, "error": {"code": 10001, "message": "签名错误"}}
            ),
        ]
        with self.assertRaisesRegex(RuntimeError, "签名错误"):
            self.script.run()
        self.assertEqual(self.script.session.request.call_count, 3)

        self.script.session.request.reset_mock()
        self.script.session.request.side_effect = [
            response(payload={"data": {"item": {"signed": False}}}),
            response(text="已登录"),
            response(payload={"success": False, "message": "黑名单限制"}),
        ]
        with self.assertRaisesRegex(RuntimeError, "黑名单限制"):
            self.script.run()
        self.assertEqual(self.script.session.request.call_count, 3)

    def test_real_data_item_structure(self):
        # 用户青龙真实返回格式: {data: {item: {signed: True, days: 808, lasted: 1}}}
        real_payload = {"data": {"item": {"signed": True, "days": 808, "lasted": 1}}}
        self.assertTrue(self.script._is_signed(real_payload))
        self.assertTrue(self.script._confirmed_success(real_payload))

        # 支持 top, data, item, data.item 各层级 signed: true
        self.assertTrue(self.script._is_signed({"signed": True}))
        self.assertTrue(self.script._is_signed({"data": {"signed": True}}))
        self.assertTrue(self.script._is_signed({"item": {"signed": True}}))
        self.assertTrue(self.script._is_signed({"data": {"item": {"signed": True}}}))
        self.assertTrue(self.script._is_signed({"data": {"item": {"signed": "true"}}}))
        self.assertTrue(self.script._is_signed({"data": {"item": {"signed": "1"}}}))

        # 嵌套 data.item 也支持 success
        self.assertTrue(
            self.script._confirmed_success({"data": {"item": {"success": True}}})
        )
        self.assertTrue(self.script._confirmed_success({"item": {"success": True}}))

    def test_code_alone_is_not_success(self):
        self.assertFalse(self.script._confirmed_success({"code": 0}))
        self.assertFalse(self.script._confirmed_success({"code": 200}))
        self.assertFalse(self.script._confirmed_success({"code": "0"}))
        self.assertFalse(self.script._confirmed_success({"code": "200"}))
        self.assertFalse(self.script._confirmed_success({"code": False}))
        self.assertFalse(self.script._confirmed_success({}))

    def test_sign_failure_stops_followup_actions(self):
        self.script.session.request.side_effect = [
            response(payload={"data": {"item": {"signed": False}}}),
            response(text="已登录"),
            response(payload={"success": False}, text="{}"),
        ]

        with self.assertRaisesRegex(RuntimeError, "签到失败"):
            self.script.run()
        self.assertEqual(self.script.session.request.call_count, 3)

    @patch("dji_bbs.time.sleep", return_value=None)
    def test_optional_zero_balance_does_not_fail_a_successful_run(self, _sleep):
        def respond(_method, url, **_kwargs):
            if "/paulsigns/user" in url:
                return response(payload={"data": {"item": {"signed": False}}})
            if url == "https://bbs.dji.com/":
                return response(text="已登录")
            if "/paulsigns/sign" in url:
                return response(payload={"success": True, "increased": 2})
            if "/reply?" in url:
                return response(payload={"success": True})
            if url == "https://v1.jinrishici.com/all.txt":
                return response(text="山高水长")
            if "op=widthdraw" in url:
                return response(text="<span>未兑换：0分</span>")
            if "mod=dji_credit" in url:
                return response(payload={"data": {"dji_credit_rmb": 0}})
            return response(text="用户主页")

        self.script.session.request.side_effect = respond
        self.assertTrue(self.script.run())

    def test_optional_balance_network_failure_is_ignored(self):
        self.script.session.request.side_effect = requests.ConnectionError("offline")

        self.script._show_balance({"Cookie": "secret=1"})

    def test_reply_csrf_is_optional_and_never_hardcoded(self):
        source = Path(dji_bbs.__file__).read_text(encoding="utf-8")

        self.assertNotIn("87be3a37-def6-4fb6-af73-aba16ff737ba", source)
        configured = dji_bbs.Script({"cookie": "secret=1", "csrf_token": "fresh-token"})
        self.assertEqual(configured.csrf_token, "fresh-token")

    @patch("dji_bbs.time.sleep", return_value=None)
    def test_reply_bonus_failure_does_not_undo_signin(self, _sleep):
        self.script._request = MagicMock(
            side_effect=[
                response(payload={"data": {"item": {"signed": False}}}),
                response(text="已登录"),
                response(payload={"success": True}),
                *[response(text="用户主页") for _ in range(10)],
                response(text="山高水长"),
                response(payload={"success": False, "message": "token expired"}),
                response(text="<span>未兑换：0分</span>"),
                response(payload={"data": {"dji_credit_rmb": 0}}),
            ]
        )

        self.assertTrue(self.script.run())


class HdlTests(unittest.TestCase):
    def setUp(self):
        self.session = MagicMock()
        self.client = hdl.HdlClient("openid", "uid", session=self.session)

    def test_requests_have_a_timeout_and_check_http_status(self):
        reply = response(payload={"code": "ok"})
        self.session.post.return_value = reply

        self.client._post("/activity/test", {})

        self.assertEqual(self.session.post.call_args.kwargs["timeout"], (10, 30))
        reply.raise_for_status.assert_called_once_with()

    @patch("hdl.notify.send")
    def test_failed_login_stops_the_workflow(self, _send):
        self.client._post = MagicMock(
            return_value={"code": 100000, "data": {"token": ""}}
        )
        self.client.query = MagicMock()

        self.assertFalse(self.client.run())
        self.client.query.assert_not_called()

    def test_success_does_not_require_optional_reward_details(self):
        self.client._post = MagicMock(
            return_value={"code": "ok", "data": {"signinQueryDetailList": []}}
        )
        self.assertTrue(self.client.signin())

    def test_explicit_already_signed_is_success(self):
        self.client._post = MagicMock(
            return_value={"code": "duplicate", "message": "今日已签到"}
        )
        self.assertTrue(self.client.signin())

    def test_optional_queries_do_not_fail_a_successful_signin(self):
        self.client.login = MagicMock(return_value=True)
        self.client.query = MagicMock(side_effect=requests.ConnectionError("offline"))
        self.client.signin = MagicMock(return_value=True)
        self.client.queryFragment = MagicMock(side_effect=ValueError("changed"))

        self.assertTrue(self.client.run())


if __name__ == "__main__":
    unittest.main()
