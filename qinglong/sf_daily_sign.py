"""
name: 顺丰速运每日签到与积分任务
cron: 35 8,22 * * *
description: 顺丰 App 分享登录、签到领礼包、日常积分任务、领奖和积分查询

env:
- sf_daily_sign 支持单个 JSON 对象、数组、含 accounts 的对象或每行一个 JSON。
  {"name":"大号","sign":"分享登录参数","channel":"weixin","device_id":"设备标识"}
- sign 取自本人顺丰 App 的 /mcs-mimp/share/app/shareLogin 查询参数，支持原值或 URL 编码值。
- 也可用本人顺丰积分网页 Cookie 中的 sessionId 值作为 session_id，与 sign 二选一。
  会话可能过期，失效后需重新登录更新。不要填写完整 Cookie。
- channel、device_id 分别取自积分页请求头 channel 和请求体 deviceId。
- 可选 user_agent、account_name（显示名）和 skip_tasks（默认 false，仅签到和查积分时设为 true）。
- 迁移上游 token.json 时取 sf 对象的内容，旧版 cookies、user_id 需换成 sign。请勿公开凭据。
- 合并四个渠道的任务，执行日常和每周浏览任务。寄件、连签、积分活动仅在达标后领奖。
- 北京时间 22 点这一轮无新增积分时静默，早间通知和失败告警照常。
- 登录、签到或积分任务失败时返回非零退出码。积分余额仅供展示，查询失败不影响签到。

移植自 https://github.com/Cat-zaizai/ZaiZaiCat-Checkin/tree/ee63c5d4e66f2dd53cf4907f8a62eb60d59a37dc/script/sf
"""

# MIT License
#
# Copyright (c) 2025 Cat-zaizai
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

from __future__ import annotations

import base64
import hashlib
import json
import random
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote
from uuid import uuid4

import notify
import requests
from common import parse_bool, require_fields, run_account_scripts, safe_notify

ORIGIN = "https://mcs-mimp-web.sf-express.com"
LOGIN = "/mcs-mimp/share/app/shareLogin"
POST = "/mcs-mimp/commonPost/"
SIGN = POST + "~memberNonactivity~integralTaskSignPlusService~automaticSignFetchPackage"
SIGN_REWARD = (
    POST + "~memberNonactivity~integralTaskSignPlusService~getUnFetchPointAndDiscount"
)
TASK_CHANNELS = ("1", "2", "3", "4")
TASKS = (
    POST + "~memberNonactivity~integralTaskStrategyService~queryPointTaskAndSignFromES"
)
FINISH = POST + "~memberEs~taskRecord~finishTask"
CLAIM = POST + "~memberNonactivity~integralTaskStrategyService~fetchIntegral"
REWARD = "/mcs-mimp/commonNoLoginPost/~memberNonactivity~integralTaskStrategyService~fetchTasksReward"
BALANCE = POST + "~memberIntegral~userInfoService~personalInfoNew"
SYS_CODE = "MCS-MIMP-CORE"
APP_UA = "SFMainland_Store_Pro/9.86.0.5 CFNetwork/3860.200.71 Darwin/25.1.0"
WEB_UA = (
    "Mozilla/5.0 (iPod; U; CPU iPhone OS 3_1 like Mac OS X; sq-AL) "
    "AppleWebKit/533.18.3 (KHTML, like Gecko) Version/4.0.5 Mobile/8B119 Safari/6533.18.3"
)


class ApiError(RuntimeError):
    """仅包含操作名和安全的诊断信息。"""


def build_sw8(path: str) -> str:
    # 保留上游 code.js 中的服务标识和页面路径，仅用于构造追踪头。
    fields = (
        1,
        str(uuid4()),
        str(uuid4()),
        0,
        "fb40817085be4e398e0b6f4b08177746",
        "web",
        "/n/ryqq/toplist/4",
        path,
    )
    return "-".join(
        str(value)
        if isinstance(value, int)
        else base64.b64encode(value.encode()).decode()
        for value in fields
    )


def normalize_id(value: object) -> str | int:
    if isinstance(value, str):
        return value.strip()
    return value if type(value) is int and value > 0 else ""


def extract_task_code(task: dict) -> str | int:
    code = normalize_id(task.get("taskCode"))
    if code:
        return code
    redirect = task.get("buttonRedirect")
    if not isinstance(redirect, str):
        return ""
    # 只解析参数，绝不访问任务返回的跳转地址。整个链接和参数可能分别编码。
    decoded = unquote(redirect)
    _, marker, param = decoded.partition("_ug_view_param=")
    if not marker:
        return ""
    param = unquote(param).strip()
    try:
        data, _ = json.JSONDecoder().raw_decode(param)
    except ValueError:
        match = re.search(r'"taskId"\s*:\s*"([^"]+)"', param)
        return match.group(1).strip() if match else ""
    return normalize_id(data.get("taskId")) if isinstance(data, dict) else ""


def is_shipping_task(task: dict) -> bool:
    action = str(task.get("actionType", ""))
    if action in {"0106", "0107", "0511"}:
        return True
    title = str(task.get("title") or "")
    if action in {"06", "07"} or title.startswith(("浏览", "查看", "点击")):
        return False
    return task.get("buttonContent") == "去寄件" or bool(
        re.search(r"寄件|寄递|寄出|寄送|寄(一|\d+)单|寄国际件|下单寄", title)
    )


def number(value: object, field: str) -> int:
    if not re.fullmatch(r"[0-9]{1,12}", str(value)):
        raise ApiError(f"{field} 缺失或格式异常")
    return int(value)


def sign_points(packages: list) -> int:
    """实物的 detailValue 可能是订单号，只累加积分类型的奖励。"""
    points = 0
    for package in packages:
        if not isinstance(package, dict) or package.get("productType") != "SFP":
            continue
        draws = package.get("productDrawVOS")
        if isinstance(draws, list) and draws:
            values = [d.get("commodityCount") for d in draws if isinstance(d, dict)]
        else:
            values = [package.get("detailValue")]
        for value in values:
            if re.fullmatch(r"[0-9]{1,12}", str(value)):
                points += int(value)
    return points


def streak_ready(task: dict) -> bool:
    progress = str(task.get("process") or "").strip(" ;")
    if not progress:
        return True  # 无进度明细时以服务端的待领取状态为准
    match = re.fullmatch(r"([0-9]+)\s*/\s*([0-9]+)", progress)
    return bool(match and int(match[1]) >= int(match[2]) > 0)


class SFClient:
    def __init__(self, account: dict, session: requests.Session):
        self.session = session
        self.sign = unquote((account.get("sign") or "").strip())
        self.session_id = (account.get("session_id") or "").strip()
        self.channel = account["channel"].strip()
        self.device_id = account["device_id"].strip()
        self.ua = (account.get("user_agent") or "").strip()
        self.user_id = ""
        self.initial_balance: int | None = None

    def request(self, operation: str, method: str, path: str, **kwargs):
        try:
            response = self.session.request(
                method, ORIGIN + path, timeout=30, allow_redirects=False, **kwargs
            )
            if not 200 <= response.status_code < 300:
                raise ApiError(f"{operation} HTTP {response.status_code}")
            result = response.json()
        except (requests.RequestException, ValueError) as exc:
            # requests 的异常可能带有完整的分享登录 URL。
            raise ApiError(
                f"{operation} 请求或解析失败 ({type(exc).__name__})"
            ) from None
        if isinstance(result, dict) and str(result.get("errorCode")) == "100111":
            raise ApiError(f"{operation} 登录已失效，请更新账号凭据")
        if (
            not isinstance(result, dict)
            or result.get("success") is not True
            or result.get("obj") is False
        ):
            raise ApiError(f"{operation} 未返回成功")
        return result.get("obj")

    def login(self) -> None:
        if self.session_id:
            self.session.cookies.set(
                "sessionId",
                self.session_id,
                domain="mcs-mimp-web.sf-express.com",
                path="/mcs-mimp/",
                secure=True,
            )
            # 使用已登录的积分页会话，先确认会员身份再执行签到或领奖。
            data = self.post("验证网页会话", BALANCE, {})
            user_id = (
                normalize_id(data.get("userId")) if isinstance(data, dict) else None
            )
            if not user_id:
                raise ApiError("网页会话未返回用户标识，请更新 session_id")
            self.user_id = quote(str(user_id), safe="")
            try:
                self.initial_balance = number(data.get("availablePoints"), "可用积分")
            except ApiError:
                print("执行前积分不可用")
            return

        data = self.request(
            "分享登录",
            "GET",
            LOGIN,
            params={"bizCode": "622", "source": "SFAPP", "sign": self.sign},
            headers={
                "User-Agent": self.ua or APP_UA,
                "Content-Type": "application/json",
                "accept-language": "zh-CN,zh-Hans;q=0.9",
                "priority": "u=3, i",
            },
        )
        user_id = normalize_id(data.get("userId")) if isinstance(data, dict) else None
        if not user_id or not self.session.cookies:
            raise ApiError("分享登录缺少用户标识或 Cookie，请更新 sign")
        # 未指定 Path 的 Cookie 默认只发往分享目录，积分接口位于同一主机的其他目录。
        for cookie in list(self.session.cookies):
            if not cookie.path_specified and cookie.path == "/mcs-mimp/share/app":
                self.session.cookies.clear(cookie.domain, cookie.path, cookie.name)
                cookie.path = "/mcs-mimp/"
                self.session.cookies.set_cookie(cookie)
        self.user_id = quote(str(user_id), safe="")
        try:
            self.initial_balance = self.balance()
        except ApiError:
            print("执行前积分不可用")

    def post(self, operation: str, path: str, body: dict):
        timestamp = str(int(time.time() * 1000))
        signature = (
            f"wwesldfs29aniversaryvdld29&timestamp={timestamp}&sysCode={SYS_CODE}"
        )
        headers = {
            "User-Agent": self.ua or WEB_UA,
            "timestamp": timestamp,
            "signature": hashlib.md5(signature.encode()).hexdigest(),
            "syscode": SYS_CODE,
            "sw8": build_sw8(path),
            "channel": self.channel,
            "platform": "SFAPP",
            "origin": ORIGIN,
            "referer": ORIGIN + "/superWelfare?citycode=&cityname=&tab=0",
            "accept-language": "zh-CN,zh;q=0.9",
            "sec-fetch-site": "same-origin",
            "sec-fetch-mode": "cors",
            "sec-fetch-dest": "empty",
            "cache-control": "no-cache",
            "pragma": "no-cache",
        }
        if path in (SIGN, SIGN_REWARD, BALANCE):
            headers.update(
                {
                    "deviceid": self.device_id,
                    "Accept": "application/json, text/plain, */*",
                    "accept-language": "zh-CN,zh-Hans;q=0.9",
                    "priority": "u=3, i",
                }
            )
        if path in (SIGN, SIGN_REWARD):
            headers["referer"] = (
                ORIGIN
                + f"/superWelfare?userId={self.user_id}&path=/superWelfare&supportShare=YES&from=appIndex&tab=1"
            )
        elif path == FINISH:
            headers["referer"] = (
                ORIGIN + "/home?from=qqjrwzx515&WC_AC_ID=111&WC_REPORT=111"
            )
        elif path == BALANCE:
            headers["channel"] = "appqiandao"
            headers["referer"] = (
                ORIGIN
                + f"/home?redirectUri=/myPoints&userId={self.user_id}&from=appqiandao"
            )
        return self.request(operation, "POST", path, headers=headers, json=body)

    def check_in(self) -> tuple[str, int]:
        data = self.post("签到", SIGN, {"comeFrom": "vioin", "channelFrom": "SFAPP"})
        state = str(data.get("hasFinishSign")) if isinstance(data, dict) else ""
        if state not in ("0", "1", "2"):
            raise ApiError("签到状态缺失或格式异常")
        status = {"0": "签到成功", "1": "今日已签到", "2": "已补领签到奖励"}[state]
        packages = data.get("integralTaskSignPackageVOList") or []
        if state == "2":
            packages = self.post("签到补领", SIGN_REWARD, {})
            if (
                not isinstance(packages, list)
                or not packages
                or not all(isinstance(item, dict) and item for item in packages)
            ):
                raise ApiError("签到补领未返回奖励")
        if data.get("countDay") is not None:
            status += f"，连续 {number(data['countDay'], '签到天数')} 天"
        points = 0
        if state != "1" and isinstance(packages, list) and packages:
            status += f"，礼包 {len(packages)} 个"
            points = sign_points(packages)
            if points:
                status += f"，签到积分 +{points}"
            for package in packages:
                if isinstance(package, dict) and package.get("commodityName"):
                    print(
                        f"签到礼包 {package['commodityName']}，有效期至 {package.get('invalidDate') or '未知'}"
                    )
        return status, points

    def task_body(self, channel: str) -> dict:
        return {"channelType": channel, "deviceId": self.device_id}

    def collect_tasks(self) -> tuple[list[tuple[str, dict]], list[str]]:
        # 同一任务只执行一次。已完成优先于待领取，待领取优先于去完成。
        priority = {"2": 1, "1": 2, "3": 3}
        selected = {}
        failures = []
        for channel in TASK_CHANNELS:
            try:
                data = self.post("查询积分任务", TASKS, self.task_body(channel))
                tasks = data.get("taskTitleLevels") if isinstance(data, dict) else None
                if not isinstance(tasks, list):
                    raise ApiError("积分任务列表缺失或格式异常")
            except ApiError as exc:
                failures.append(f"渠道 {channel} {exc}")
                continue
            for index, task in enumerate(tasks, 1):
                if not isinstance(task, dict) or not task.get("taskPeriod"):
                    failures.append(f"渠道 {channel} 任务 {index} 格式异常")
                    continue
                status = str(task.get("status"))
                if status not in priority:
                    failures.append(f"渠道 {channel} 任务 {index} 状态异常")
                    continue
                code = extract_task_code(task)
                key = str(code) if code else (channel, index)
                previous = selected.get(key)
                if (
                    previous is None
                    or priority[status] > priority[str(previous[1]["status"])]
                ):
                    selected[key] = (channel, task)
        return list(selected.values()), failures

    def claim(self, task: dict, channel: str) -> int | None:
        ids = {
            "strategyId": normalize_id(task.get("strategyId")),
            "taskId": normalize_id(task.get("taskId")),
            "taskCode": extract_task_code(task),
        }
        if not all(ids.values()):
            raise ApiError("缺少领取参数")
        result = self.post("领取待领积分", CLAIM, {**self.task_body(channel), **ids})
        amount = result.get("point") if isinstance(result, dict) else None
        if amount is None:
            amount = task.get("awardIntegral")
        return number(amount, "待领奖励积分") if amount is not None else None

    def daily_tasks(self) -> tuple[str, list[str], bool]:
        tasks, failures = self.collect_tasks()
        completed = points = skipped = pending_shipping = claimed = 0
        claimed_points = shipping_points = pending_streaks = 0
        pending = []
        for index, (channel, task) in enumerate(tasks, 1):
            period = task["taskPeriod"]
            status = str(task["status"])
            title = str(task.get("title") or "")
            shipping = is_shipping_task(task)
            streak = "连签" in title or "连续签到" in title
            if status == "3" or not (period in ("D", "W") or shipping or streak):
                continue
            if streak and (status != "1" or not streak_ready(task)):
                pending_streaks += 1
                continue
            if status == "1":
                try:
                    amount = self.claim(task, channel)
                    claimed += 1
                    if shipping:
                        shipping_points += amount or 0
                    else:
                        claimed_points += amount or 0
                except ApiError as exc:
                    failures.append(f"任务 {index} {exc}")
                continue
            if shipping:
                pending_shipping += 1
                continue
            action = str(task.get("actionType", ""))
            if period == "W" and action != "06":
                continue
            if action in ("0504", "0505", "0506") or any(
                word in title for word in ("兑换", "积分兑", "生活特权福利")
            ):
                continue
            code = extract_task_code(task)
            if not code:
                skipped += 1
                continue
            pending.append((index, code, channel, period))

        weekly = 0
        for index, code, channel, period in pending:
            time.sleep(random.uniform(10, 15))
            try:
                self.post("完成任务", FINISH, {"taskCode": code})
                if period == "W":
                    weekly += 1
                else:
                    completed += 1
                rewards = self.post("领取积分", REWARD, self.task_body(channel))
                if not isinstance(rewards, list) or not all(
                    isinstance(item, dict) for item in rewards
                ):
                    raise ApiError("奖励列表格式异常")
                points += sum(number(item.get("point"), "奖励积分") for item in rewards)
            except ApiError as exc:
                failures.append(f"任务 {index} {exc}")
        report = f"完成 {completed} 项日常任务"
        if weekly:
            report += f"，完成 {weekly} 项周任务"
        report += f"，领取 {points} 积分"
        if claimed:
            report += f"，另领取 {claimed} 项待领奖励"
        if claimed_points:
            report += f"，补领积分 +{claimed_points}"
        if shipping_points:
            report += f"，寄件积分 +{shipping_points}"
        if pending_shipping:
            report += f"，保留 {pending_shipping} 项寄件任务，等待实际寄件"
        if pending_streaks:
            report += f"，保留 {pending_streaks} 项连签任务"
        if skipped:
            report += f"，跳过 {skipped} 项无任务代码的任务"
        return report, failures, points + claimed_points + shipping_points > 0

    def balance(self) -> int:
        data = self.post("查询积分", BALANCE, {})
        return number(
            data.get("availablePoints") if isinstance(data, dict) else None, "可用积分"
        )


class Script:
    def __init__(self, account: dict, *, evening: bool = False):
        if bool(account.get("sign")) == bool(account.get("session_id")):
            raise ValueError("sign 和 session_id 必须且只能填写一个")
        credential = "session_id" if account.get("session_id") else "sign"
        require_fields(account, credential, "channel", "device_id")
        for key in (credential, "channel", "device_id", "user_agent"):
            value = account.get(key)
            if key == "user_agent" and value in (None, ""):
                continue
            if (
                not isinstance(value, str)
                or not value.strip()
                or not value.isprintable()
            ):
                raise ValueError(f"{key} 必须是非空单行字符串")
        if credential == "session_id" and not re.fullmatch(
            r"[A-Za-z0-9._-]{16,128}", account[credential].strip()
        ):
            raise ValueError("session_id 格式无效，请仅填写 sessionId 的值")
        self.account = account
        self.evening = evening
        self.name = (
            account.get("name")
            or account.get("account_name")
            or account.get("username")
            or "顺丰账号"
        )
        self.skip_tasks = parse_bool(
            account.get("skip_tasks"), default=False, field_name="skip_tasks"
        )
        self.last_error = ""

    def run(self) -> bool:
        print(f"开始执行顺丰任务 [{self.name}]")
        with requests.Session() as session:
            client = SFClient(self.account, session)
            try:
                client.login()
                sign_report, sign_points_earned = client.check_in()
                report = [sign_report]
                print(report[0])
            except ApiError as exc:
                self.last_error = str(exc)
                return False

            failures = []
            received_reward = sign_points_earned > 0
            if not self.skip_tasks:
                time.sleep(random.uniform(2, 5))
                try:
                    tasks, failures, task_reward = client.daily_tasks()
                    received_reward |= task_reward
                    print(tasks)
                    report.append(tasks)
                except ApiError as exc:
                    failures.append(str(exc))
            try:
                after = client.balance()
                before = client.initial_balance
                if before is None:
                    report.append(f"可用积分 {after}")
                else:
                    delta = after - before
                    received_reward = delta > 0
                    report.append(f"本次净增 {delta:+d} 积分，余额 {before} → {after}")
            except ApiError as exc:
                report.append(f"积分查询不可用（{exc}）")
            print(report[-1])

        if failures:
            self.last_error = "、".join(failures)
            return False
        if self.evening and not received_reward:
            print("晚间未领取积分，跳过成功推送")
            return True
        safe_notify(notify, "顺丰速运每日任务", f"[{self.name}] " + "，".join(report))
        return True


def main() -> int:
    first = True
    evening = datetime.now(timezone(timedelta(hours=8))).hour == 22

    def create_script(account: dict) -> Script:
        nonlocal first
        script = Script(account, evening=evening)
        if not first:
            time.sleep(random.uniform(3, 8))
        first = False
        return script

    return run_account_scripts(__file__, create_script, notify_module=notify).exit_code


if __name__ == "__main__":
    raise SystemExit(main())
