from __future__ import annotations

import base64
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit
from uuid import UUID

import requests

QINGLONG = Path(__file__).resolve().parents[1] / "qinglong"
if str(QINGLONG) not in sys.path:
    sys.path.insert(0, str(QINGLONG))

import sf_daily_sign as sf

ACCOUNT = {
    "account_name": "测试",
    "sign": "private%2Bsign%3D",
    "channel": "weixin",
    "device_id": "mock-device",
}
WEB_ACCOUNT = {
    "name": "网页",
    "channel": "weixin",
    "device_id": "test-device",
    "session_id": "mock-private-session-id",
    "skip_tasks": True,
}


def response(obj=None, *, success=True, status=200, cookie=False):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(
        {"success": success, "obj": obj, "errorMessage": "private-error"}
    ).encode()
    # 在适配器边界模拟响应，让 requests 自己处理 Cookie 和请求编码。
    message = Message()
    if cookie:
        message.add_header("Set-Cookie", "session=private-cookie; Secure")
    result.raw = SimpleNamespace(_original_response=SimpleNamespace(msg=message))
    return result


def login():
    return response({"userId": "private-user"}, cookie=True)


def signed():
    return response({"hasFinishSign": 1, "countDay": 4})


def daily(code):
    return {"taskPeriod": "D", "status": 2, "taskCode": code}


class SFTests(unittest.TestCase):
    def setUp(self):
        self.send = self.enterContext(
            patch.object(requests.adapters.HTTPAdapter, "send")
        )
        self.notify = self.enterContext(patch.object(sf.notify, "send"))
        self.now = self.enterContext(patch.object(sf, "datetime")).now.return_value
        self.now.hour = 8
        self.sleep = self.enterContext(patch.object(sf.time, "sleep"))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    def execute(self, responses, account=ACCOUNT):
        self.send.side_effect = responses
        with patch.dict(os.environ, {"sf_daily_sign": json.dumps(account)}):
            return sf.main()

    def requests_sent(self):
        return [call.args[0] for call in self.send.call_args_list]

    def test_only_evening_suppresses_success_for_pending_shipping(self):
        task = {**daily("intl"), "actionType": "0107"}
        for hour in (22, 8):
            self.now.hour = hour
            self.assertEqual(
                self.execute(
                    [
                        login(),
                        signed(),
                        response({"taskTitleLevels": [task]}),
                        response({"availablePoints": 113}),
                    ]
                ),
                0,
            )
            if hour == 22:
                self.notify.assert_not_called()
        self.notify.assert_called_once()

    def test_evening_notifies_only_accounts_that_earned_points(self):
        self.now.hour = 22
        responses = []
        for points in (0, 3):
            responses.extend(
                [
                    login(),
                    signed(),
                    response({"taskTitleLevels": [daily("view")]}),
                    response(),
                    response([{"point": points}]),
                    response({"availablePoints": 113 + points}),
                ]
            )
        self.assertEqual(
            self.execute(responses, [ACCOUNT, {**ACCOUNT, "name": "B"}]), 0
        )
        self.notify.assert_called_once()
        self.assertIn("[B]", self.notify.call_args.args[1])
        self.assertIn("领取 3 积分", self.notify.call_args.args[1])

    def test_sign_tasks_reward_and_balance(self):
        tasks = [
            {**daily("other"), "taskPeriod": "W"},
            {**daily("done"), "status": 3},
            {**daily("done"), "status": "3"},
            daily(""),
            daily("new"),
        ]
        sign = {
            "hasFinishSign": 0,
            "countDay": 5,
            "integralTaskSignPackageVOList": [{"commodityName": "优惠券"}],
        }
        with patch.object(sf.time, "time", return_value=1700000000):
            code = self.execute(
                [
                    login(),
                    response(sign),
                    response({"taskTitleLevels": tasks}),
                    response(),
                    response([{"point": 2}, {"point": "3"}]),
                    response({"availablePoints": 100}),
                ],
                {**ACCOUNT, "skip_tasks": "false", "user_agent": "TestApp"},
            )
        self.assertEqual(code, 0)
        sent = self.requests_sent()
        self.assertEqual(
            [urlsplit(r.url).path for r in sent],
            [sf.LOGIN, sf.SIGN, sf.TASKS, sf.FINISH, sf.REWARD, sf.BALANCE],
        )
        self.assertEqual(
            parse_qs(urlsplit(sent[0].url).query),
            {"bizCode": ["622"], "source": ["SFAPP"], "sign": ["private+sign="]},
        )
        for request in sent[1:]:
            self.assertEqual(request.method, "POST")
            self.assertTrue(request.url.startswith(sf.ORIGIN + "/"))
            self.assertEqual(request.headers["Cookie"], "session=private-cookie")
            self.assertEqual(request.headers["User-Agent"], "TestApp")
            self.assertEqual(
                request.headers["signature"], "35e3c6a03d0b2cdd7cf59147ba23af16"
            )
            trace = request.headers["sw8"].split("-")
            self.assertEqual((trace[0], trace[3]), ("1", "0"))
            self.assertEqual(UUID(base64.b64decode(trace[1]).decode()).version, 4)
            self.assertNotEqual(trace[1], trace[2])
            self.assertEqual(
                [base64.b64decode(v).decode() for v in trace[4:]],
                [
                    "fb40817085be4e398e0b6f4b08177746",
                    "web",
                    "/n/ryqq/toplist/4",
                    urlsplit(request.url).path,
                ],
            )
        self.assertTrue(
            all(call.kwargs["timeout"] == 30 for call in self.send.call_args_list)
        )
        self.assertEqual(sent[1].headers["deviceid"], "mock-device")
        self.assertEqual(sent[1].headers["channel"], "weixin")
        self.assertEqual(
            json.loads(sent[1].body), {"comeFrom": "vioin", "channelFrom": "SFAPP"}
        )
        self.assertEqual(
            json.loads(sent[2].body), {"deviceId": "mock-device", "channelType": "1"}
        )
        self.assertEqual(sent[2].body, sent[4].body)
        self.assertEqual(json.loads(sent[3].body), {"taskCode": "new"})
        self.assertEqual(sent[5].headers["channel"], "appqiandao")
        message = self.notify.call_args.args[1]
        for field in (
            "测试",
            "连续 5 天",
            "礼包 1 个",
            "完成 1 项",
            "领取 5 积分",
            "可用积分 100",
        ):
            self.assertIn(field, message)
        self.assertNotIn("private", self.output.getvalue() + message)

    def test_redirect_nested_encoding_and_direct_code_priority(self):
        self.assertEqual(sf.extract_task_code({"taskCode": 123}), 123)
        self.assertEqual(sf.extract_task_code({"taskCode": True}), "")
        param = quote(json.dumps({"taskId": "code+1"}))
        redirect = "https://example.invalid/?_ug_view_param=" + param + "&source=app"
        for link in (redirect, quote(redirect)):
            self.assertEqual(sf.extract_task_code({"buttonRedirect": link}), "code+1")
        self.assertEqual(
            sf.extract_task_code({**daily("direct"), "buttonRedirect": redirect}),
            "direct",
        )
        self.assertEqual(
            sf.extract_task_code({"buttonRedirect": "?_ug_view_param=[]"}), ""
        )

    def test_invalid_config_fails_before_network(self):
        for changes in (
            {"sign": " "},
            {"device_id": None},
            {"channel": "a\nb"},
            {"skip_tasks": "maybe"},
            {"session_id": "mock-private-session-id"},
            {"sign": None, "session_id": "sessionId=mock-private-session-id; a=b"},
            {"sign": None, "session_id": "mock-private-session-id\nX-Test: value"},
        ):
            self.assertNotEqual(self.execute([], {**ACCOUNT, **changes}), 0)
        self.send.assert_not_called()

    def test_web_session_validates_identity_and_does_not_leak_to_app_account(self):
        self.assertEqual(
            self.execute(
                [
                    response({"userId": "member-2"}),
                    signed(),
                    response({"availablePoints": 50}),
                    login(),
                    signed(),
                    response({"availablePoints": 10}),
                ],
                [WEB_ACCOUNT, {**ACCOUNT, "skip_tasks": True}],
            ),
            0,
        )
        sent = self.requests_sent()
        self.assertEqual(
            [urlsplit(r.url).path for r in sent],
            [sf.BALANCE, sf.SIGN, sf.BALANCE, sf.LOGIN, sf.SIGN, sf.BALANCE],
        )
        for req in sent[:3]:
            self.assertEqual(req.headers["Cookie"], "sessionId=mock-private-session-id")
            self.assertTrue(req.url.startswith(sf.ORIGIN + "/mcs-mimp/"))
        self.assertIn("userId=member-2", sent[1].headers["referer"])
        self.assertNotIn("Cookie", sent[3].headers)
        self.assertNotIn(
            WEB_ACCOUNT["session_id"],
            self.output.getvalue() + str(self.notify.call_args_list),
        )

    def test_expired_web_session_stops_before_sign_and_hides_credentials(self):
        for error in (
            response(success=False),
            response({}),
            requests.Timeout(WEB_ACCOUNT["session_id"]),
        ):
            self.send.reset_mock()
            self.assertEqual(self.execute([error], WEB_ACCOUNT), 1)
            self.assertEqual(self.send.call_count, 1)
        self.assertNotIn(
            WEB_ACCOUNT["session_id"],
            self.output.getvalue() + str(self.notify.call_args_list),
        )

    def test_failure_does_not_expose_secrets_or_continue_after_login(self):
        invalid_json = response()
        invalid_json._content = b"private-html"
        for error in (
            requests.Timeout("https://example.invalid?sign=private"),
            response(status=403),
            response(status=302),
            invalid_json,
            response({"userId": 15}),
            response({}, cookie=True),
            response({"userId": 15}, success="false", cookie=True),
        ):
            self.send.reset_mock()
            self.assertNotEqual(self.execute([error]), 0)
            self.assertEqual(self.send.call_count, 1)
        self.assertNotIn(
            "private", self.output.getvalue() + str(self.notify.call_args_list)
        )

    def test_sign_rejection_and_missing_confirmation_stop_tasks(self):
        for error in (
            response(success=False),
            response({}),
            response({"hasFinishSign": "false"}),
        ):
            self.send.reset_mock()
            self.assertNotEqual(self.execute([login(), error]), 0)
            self.assertEqual(self.send.call_count, 2)

    def test_empty_list_is_distinct_from_failed_query(self):
        for tasks, expected in (
            (response({"taskTitleLevels": []}), 0),
            (response({}), 1),
            (response(success=False), 1),
        ):
            self.assertEqual(
                self.execute(
                    [login(), signed(), tasks, response({"availablePoints": 0})]
                ),
                expected,
            )

    def test_finish_and_reward_failures_do_not_block_later_tasks(self):
        code = self.execute(
            [
                login(),
                signed(),
                response({"taskTitleLevels": [daily("a"), daily("b"), daily("c")]}),
                response(success=False),
                response(),
                response(success=False),
                response(),
                response([{"point": 8}]),
                response({"availablePoints": 12}),
            ]
        )
        self.assertEqual(code, 1)
        self.assertEqual(
            [urlsplit(r.url).path for r in self.requests_sent()[3:]],
            [sf.FINISH, sf.FINISH, sf.REWARD, sf.FINISH, sf.REWARD, sf.BALANCE],
        )
        self.assertIn("领取 8 积分", self.output.getvalue())
        self.assertIn("完成任务", self.notify.call_args.args[1])
        self.assertIn("领取积分", self.notify.call_args.args[1])

    def test_shipping_waits_for_real_shipment_but_browsing_still_runs(self):
        tasks = [
            {**daily("intl"), "actionType": "0107", "title": "寄一单国际件"},
            {**daily("monthly"), "actionType": "0106", "taskPeriod": "M"},
            {**daily("other"), "title": "累计寄件"},
            {**daily("view"), "title": "浏览寄件页", "actionType": "06"},
        ]
        self.assertEqual(
            self.execute(
                [
                    login(),
                    signed(),
                    response({"taskTitleLevels": tasks}),
                    response(),
                    response([{"point": 1}]),
                    response({"availablePoints": 114}),
                ]
            ),
            0,
        )
        sent = self.requests_sent()
        self.assertEqual(len(sent), 6)
        self.assertEqual(json.loads(sent[3].body), {"taskCode": "view"})
        self.assertIn("保留 3 项寄件任务", self.notify.call_args.args[1])

    def test_claim_ready_shipping_rewards_including_monthly_without_finish(self):
        self.now.hour = 22
        ids = {"strategyId": 15, "taskId": "id", "taskCode": "ship"}
        task = {**ids, "taskPeriod": "M", "status": "1", "actionType": "0106"}
        tasks = [task, {**task, "status": 3}, {**task, "status": 2}]
        self.assertEqual(
            self.execute(
                [
                    login(),
                    signed(),
                    response({"taskTitleLevels": tasks}),
                    response(),
                    response({"availablePoints": 118}),
                ]
            ),
            0,
        )
        sent = self.requests_sent()
        self.assertEqual(len(sent), 5)
        self.assertEqual(urlsplit(sent[3].url).path, sf.CLAIM)
        self.assertEqual(
            json.loads(sent[3].body),
            {**ids, "channelType": "1", "deviceId": "mock-device"},
        )
        self.assertIn("另领取 1 项待领奖励", self.notify.call_args.args[1])
        self.assertIn("保留 1 项寄件任务", self.notify.call_args.args[1])

    def test_evening_claim_with_explicit_zero_points_is_silent(self):
        self.now.hour = 22
        task = {
            **daily("ship"),
            "actionType": "0107",
            "status": 1,
            "taskId": "id",
            "strategyId": 2,
            "awardIntegral": 5,
        }
        self.assertEqual(
            self.execute(
                [
                    login(),
                    signed(),
                    response({"taskTitleLevels": [task]}),
                    response({"point": 0}),
                    response({"availablePoints": 113}),
                ]
            ),
            0,
        )
        self.notify.assert_not_called()

    def test_claim_failure_never_falls_back_to_finish(self):
        self.now.hour = 22
        task = {
            **daily("ship"),
            "actionType": "0107",
            "status": 1,
            "taskId": "id",
            "strategyId": 2,
        }
        self.assertEqual(
            self.execute(
                [
                    login(),
                    signed(),
                    response({"taskTitleLevels": [task]}),
                    response(success=False),
                    response({"availablePoints": 113}),
                ]
            ),
            1,
        )
        self.assertNotIn(
            sf.FINISH, [urlsplit(r.url).path for r in self.requests_sent()]
        )
        self.assertIn("领取待领积分", self.notify.call_args.args[1])

    def test_malformed_reward_does_not_count_as_success(self):
        for rewards in (None, {}, [{"point": True}], [{"point": -1}]):
            self.assertEqual(
                self.execute(
                    [
                        login(),
                        signed(),
                        response({"taskTitleLevels": [daily("a")]}),
                        response(),
                        response(rewards),
                        response({"availablePoints": 0}),
                    ]
                ),
                1,
            )

    def test_sign_only_and_optional_balance_failure(self):
        code = self.execute(
            [login(), signed(), requests.Timeout("private")],
            {**ACCOUNT, "skip_tasks": True},
        )
        self.assertEqual(code, 0)
        self.assertEqual(self.send.call_count, 3)
        self.sleep.assert_not_called()
        self.assertIn("今日已签到", self.notify.call_args.args[1])
        self.assertIn("积分查询不可用", self.notify.call_args.args[1])

    def test_accounts_have_separate_cookies_and_partial_failure_is_nonzero(self):
        accounts = {
            "accounts": [{**ACCOUNT, "skip_tasks": True}, {**ACCOUNT, "name": "B"}]
        }
        self.assertEqual(
            self.execute(
                [
                    login(),
                    signed(),
                    response({"availablePoints": 0}),
                    response({"userId": 2}),
                ],
                accounts,
            ),
            1,
        )
        self.assertNotIn("Cookie", self.requests_sent()[-1].headers)
        self.sleep.assert_called_once()
        self.assertTrue(3 <= self.sleep.call_args.args[0] <= 8)
        self.assertIn("1/2 个成功", self.output.getvalue())
        self.assertIn("B", self.notify.call_args.args[1])
