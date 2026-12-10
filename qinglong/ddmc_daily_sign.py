"""
name: 叮咚买菜每日签到与积分任务
cron: 20 8 * * *
description: 叮咚买菜 App 每日签到 + 积分福利中心浏览任务（浏览今日疯抢/品质之爱/超市活动/新品/AI 饮食管家等）

env:
- `ddmc_daily_sign`: JSON 对象、JSON 数组或每行一个 JSON。字段说明：
  - `cookie`: 必需，`DDXQSESSID` 的值或完整 Cookie 字符串（脚本只保留 `DDXQSESSID`）
  - `name`: 可选，账号显示名
  - `latitude` / `longitude`: 可选，默认无锡市 31.476022 / 120.329094，用于解析站点
  - `station_id` / `city_number` / `city_name`: 可选，显式指定可跳过站点解析
  - `browse_seconds`: 可选，浏览任务上报停留秒数，默认 15
  - `skip_sign_in` / `skip_browse`: 可选，布尔开关

示例：
- `{"cookie": "DDXQSESSID=xxxxxxxx"}`
- `{"cookie": "DDXQSESSID=xxxxxxxx", "latitude": "31.476022", "longitude": "120.329094"}`
"""

from __future__ import annotations

import hashlib
import random
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests

CURRENT_DIR = Path(__file__).resolve().parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

import notify
from common import (
    parse_bool,
    require_fields,
    run_account_scripts,
    safe_notify,
)

GW_ORIGIN = "https://gw.api.ddxq.mobi"
SUNQUAN_ORIGIN = "https://sunquan.api.ddxq.mobi"
USER_ORIGIN = "https://user.api.ddxq.mobi"

LOCATION_PATH = "/api/v2/user/location/refresh/"
MY_PAGE_PATH = "/userportal-service/api/v1/user/queryMyPage/"
SIGN_IN_PATH = "/api/v2/user/signin/"
CONSULT_PATH = "/promocore-service/client/welfare/center/v1/consult"
CREATE_MISSION_PATH = "/promomission-service/mission/search/new/createUserMission"
NOTICE_PATH = "/promomission-service/mission/notice/v1/notice"

COOKIE_KEY = "DDXQSESSID"
DEFAULT_LATITUDE = "31.476022"
DEFAULT_LONGITUDE = "120.329094"
DEFAULT_BROWSE_SECONDS = 15
REQUEST_TIMEOUT = 15
TASK_INTERVAL_SECONDS = 1.5
MAX_SAFE_POINTS = 10_000_000

# 业务码
CODE_OK = 0
CODE_LOGIN_EXPIRED = {1111, 9007}
CODE_MISSION_CLAIMED = 5011
CODE_MISSION_EXPIRED = 2013

# consult 返回的 missionType -> (notice 使用的 pageId 或 "uuid" 占位, notice 使用的 missionType)
BROWSE_RULES: dict[str, tuple[str, str]] = {
    "view_cms_page": ("uuid", "scan"),
    "view_flash_sale": ("PAGE_NEW_FlASHSALE_V3", "promo_scan"),
    "free_taste": ("NEW_PRODUCT_CHANNEL_TASK", "scan"),
    "AIdiet_chat": ("AIchat_Page", "scan"),
}

# 需要下单/系统权限/填资料的任务，无法纯接口完成；只做「领取」，不尝试上报
CLAIM_ONLY_MISSION_TYPES = {
    "order_complete_cumulative",
    "open_remind_notify",
    "complete_person_info",
}


class ApiError(RuntimeError):
    """接口调用失败。"""

    def __init__(self, message: str, code: Any = None):
        super().__init__(message)
        self.code = code


def parse_cookie(raw: Any) -> str:
    """从完整 Cookie 或裸值中提取 DDXQSESSID，其余字段一律丢弃。"""
    if isinstance(raw, dict):
        value = raw.get(COOKIE_KEY) or raw.get(COOKIE_KEY.lower())
        text = str(value or "").strip()
    else:
        text = str(raw or "").strip()

    if not text:
        return ""

    if "=" not in text:
        value = text
    else:
        value = ""
        for part in text.split(";"):
            if "=" not in part:
                continue
            key, _, val = part.partition("=")
            if key.strip() == COOKIE_KEY:
                value = val.strip()
                break

    if not value or len(value) > 512 or any(ch in value for ch in "\r\n\0"):
        return ""
    return value


def safe_points(raw: Any) -> int | None:
    """严格解析积分，避免 bool/负数/异常大值。"""
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if 0 <= value <= MAX_SAFE_POINTS:
        return value
    return None


def sign_payload(payload: dict[str, Any]) -> str:
    """客户端签名仅作形式兼容；服务端未校验签名，这里保持稳定的 md5 形式。"""
    items = sorted((str(k), str(v)) for k, v in payload.items() if k != "sign")
    raw = "&".join(f"{k}={v}" for k, v in items)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def mission_page_id(mission: dict[str, Any]) -> tuple[str, str] | None:
    """根据 consult 返回的任务解出 (pageId, notice missionType)。"""
    mission_type = str(mission.get("missionType") or "")
    rule = BROWSE_RULES.get(mission_type)
    if not rule:
        return None
    page_id, notice_type = rule
    if page_id == "uuid":
        query = parse_qs(urlparse(str(mission.get("link") or "")).query)
        page_id = (query.get("uuid") or [""])[0].strip()
        if not page_id:
            return None
    return page_id, notice_type


class DdmcClient:
    """叮咚买菜接口客户端。登录态仅依赖 DDXQSESSID。"""

    def __init__(
        self,
        cookie_value: str,
        *,
        latitude: str,
        longitude: str,
        station_id: str = "",
        city_number: str = "",
        city_name: str = "",
    ):
        self.cookie_value = cookie_value
        self.latitude = latitude
        self.longitude = longitude
        self.station_id = station_id
        self.city_number = city_number
        self.city_name = city_name
        self.device_id = hashlib.sha1(cookie_value.encode("utf-8")).hexdigest()[:40]
        self.session = requests.Session()
        self.session.trust_env = False

    # ---------- 基础请求 ----------

    def _headers(self) -> dict[str, str]:
        headers = {
            "cookie": f"{COOKIE_KEY}={self.cookie_value}",
            "accept": "*/*",
            "accept-encoding": "gzip, deflate",
            "content-type": "application/json",
            "user-agent": (
                f"xzone/13.16.1 station_id/{self.station_id} device_id/{self.device_id}"
            ),
            "ddmc-api-version": "13.16.1",
            "ddmc-app-client-id": "1",
            "ddmc-build-version": "2226",
            "ddmc-channel": "App Store",
            "ddmc-country-code": "CN",
            "ddmc-device-id": self.device_id,
            "ddmc-device-model": "iPhone17,2",
            "ddmc-device-name": "iPhone 16 Pro Max",
            "ddmc-language-code": "zh",
            "ddmc-latitude": self.latitude,
            "ddmc-locale-identifier": "zh_CN",
            "ddmc-longitude": self.longitude,
            "ddmc-os-version": "27.3",
        }
        if self.city_number:
            headers["ddmc-city-number"] = self.city_number
        if self.station_id:
            headers["ddmc-station-id"] = self.station_id
        return headers

    def _payload(self, extra: dict[str, Any], *, profile: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "api_version": "13.16.1" if profile == "gw" else "9.7.3",
            "app_version": "13.16.1" if profile == "gw" else "2.105.6",
            "app_client_id": 3 if profile == "gw" else "1",
            "app_client_name": "wechat" if profile == "gw" else "activity",
            "app_type": "",
            "buildVersion": "2226",
            "channel": "App Store",
            "countryCode": "CN",
            "device_id": self.device_id,
            "device_model": "iPhone17,2",
            "device_name": "iPhone 16 Pro Max",
            "idfa": "",
            "ip": "",
            "languageCode": "zh",
            "latitude": float(self.latitude),
            "localeIdentifier": "zh_CN",
            "longitude": float(self.longitude),
            "native_version": "13.16.1",
            "night": 0,
            "os_version": "18.7" if profile != "gw" else "27.3",
            "real_open_time_split_order": 0,
            "seqid": random.randint(2_000_000_000, 2_200_000_000),
        }
        if self.city_number:
            payload["city_number"] = self.city_number
        if self.city_name:
            payload["city_name"] = self.city_name
        if self.station_id:
            payload["station_id"] = self.station_id
        payload["time"] = str(int(time.time()))
        payload.update(extra)
        payload["sign"] = sign_payload(payload)
        return payload

    def _post(
        self, origin: str, path: str, extra: dict[str, Any], *, profile: str = "gw"
    ) -> dict[str, Any]:
        payload = self._payload(extra, profile=profile)
        try:
            response = self.session.post(
                f"{origin}{path}",
                json=payload,
                headers=self._headers(),
                timeout=REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            raise ApiError("网络请求异常") from exc
        return self._decode(response, path)

    def _get(self, origin: str, path: str, params: dict[str, Any]) -> dict[str, Any]:
        query = dict(params)
        query.setdefault("api_version", "13.16.1")
        query.setdefault("app_client_id", "1")
        query.setdefault("time", str(int(time.time())))
        if self.city_number:
            query.setdefault("city_number", self.city_number)
        if self.station_id:
            query.setdefault("station_id", self.station_id)
        query["sign"] = sign_payload(query)
        try:
            response = self.session.get(
                f"{origin}{path}",
                params=query,
                headers=self._headers(),
                timeout=REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            raise ApiError("网络请求异常") from exc
        return self._decode(response, path)

    @staticmethod
    def _decode(response: requests.Response, path: str) -> dict[str, Any]:
        if response.status_code != 200:
            raise ApiError(f"HTTP {response.status_code} ({path})")
        try:
            data = response.json()
        except ValueError as exc:
            raise ApiError(f"响应不是有效 JSON ({path})") from exc
        if not isinstance(data, dict):
            raise ApiError(f"响应格式异常 ({path})")
        code = data.get("code")
        if isinstance(code, bool):
            code = None
        if code in CODE_LOGIN_EXPIRED:
            raise ApiError("登录态已失效，请重新抓取 Cookie", code)
        return data

    # ---------- 业务接口 ----------

    def refresh_location(self) -> None:
        """按坐标解析站点，补齐 station_id / city_number / city_name。"""
        if self.station_id and self.city_number and self.city_name:
            return
        data = self._get(
            SUNQUAN_ORIGIN,
            LOCATION_PATH,
            {"latitude": self.latitude, "longitude": self.longitude},
        )
        if data.get("code") != CODE_OK:
            raise ApiError(f"站点解析失败: {data.get('message') or data.get('msg')}")
        info = data.get("data") or {}
        station = info.get("station_info") or {}
        self.station_id = str(info.get("station_id") or station.get("id") or "")
        self.city_number = str(
            info.get("city_number") or station.get("city_number") or ""
        )
        self.city_name = str(station.get("city_name") or "")
        if not (self.station_id and self.city_number):
            raise ApiError("站点解析失败: 未返回 station_id / city_number")

    def points(self) -> int | None:
        data = self._get(USER_ORIGIN, MY_PAGE_PATH, {"needMissionInfo": "0"})
        if data.get("code") != CODE_OK:
            raise ApiError(f"积分查询失败: {data.get('msg')}")
        info = ((data.get("data") or {}).get("assertInfo") or {}).get("pointInfo") or {}
        return safe_points(info.get("value"))

    def sign_in(self) -> dict[str, Any]:
        data = self._post(SUNQUAN_ORIGIN, SIGN_IN_PATH, {}, profile="activity")
        if data.get("code") != CODE_OK:
            raise ApiError(f"签到失败: {data.get('msg')}", data.get("code"))
        return data.get("data") or {}

    def welfare_missions(self) -> list[dict[str, Any]]:
        data = self._post(GW_ORIGIN, CONSULT_PATH, {"app_platform_id": 1})
        if data.get("code") != CODE_OK:
            raise ApiError(f"任务列表获取失败: {data.get('msg')}", data.get("code"))
        module = (data.get("data") or {}).get("pointMissionModule") or []
        return [item for item in module if isinstance(item, dict)]

    def claim_mission(self, mission_id: int) -> tuple[bool, str]:
        data = self._post(GW_ORIGIN, CREATE_MISSION_PATH, {"missionId": mission_id})
        code = data.get("code")
        if code == CODE_OK:
            return True, "领取成功"
        if code == CODE_MISSION_CLAIMED:
            return True, "已领取"
        return False, str(data.get("msg") or f"领取失败({code})")

    def report_mission(
        self,
        mission_id: int,
        *,
        page_id: str,
        mission_type: str,
        seconds: int,
    ) -> tuple[bool, str]:
        payload = {
            "missionId": mission_id,
            "missionType": mission_type,
            "pageId": page_id,
            "seconds": seconds,
            "cityCode": self.city_number,
            "app_client_name": "wechat",
            "serialNo": f"{int(time.time() * 1000)}.{random.randint(1000, 9999)}",
        }
        data = self._post(GW_ORIGIN, NOTICE_PATH, payload)
        code = data.get("code")
        if code == CODE_OK:
            return True, "上报成功"
        return False, str(data.get("msg") or f"上报失败({code})")


class Script:
    """叮咚买菜每日签到 + 积分福利中心浏览任务。"""

    def __init__(self, account: dict[str, Any]):
        self.account = account
        require_fields(account, "cookie")

        self.display_name = str(account.get("name") or "叮咚账号")
        self.cookie_value = parse_cookie(account.get("cookie"))
        if not self.cookie_value:
            raise ValueError(f"cookie 中缺少有效的 {COOKIE_KEY}")

        self.latitude = str(account.get("latitude") or DEFAULT_LATITUDE)
        self.longitude = str(account.get("longitude") or DEFAULT_LONGITUDE)
        self.skip_sign_in = parse_bool(
            account.get("skip_sign_in"), default=False, field_name="skip_sign_in"
        )
        self.skip_browse = parse_bool(
            account.get("skip_browse"), default=False, field_name="skip_browse"
        )
        seconds = account.get("browse_seconds") or DEFAULT_BROWSE_SECONDS
        try:
            self.browse_seconds = max(int(seconds), 1)
        except (TypeError, ValueError) as exc:
            raise ValueError("browse_seconds 必须是整数") from exc

        self.client = DdmcClient(
            self.cookie_value,
            latitude=self.latitude,
            longitude=self.longitude,
            station_id=str(account.get("station_id") or ""),
            city_number=str(account.get("city_number") or ""),
            city_name=str(account.get("city_name") or ""),
        )
        self.last_error: str | None = None
        self._done: list[str] = []

    def run(self) -> bool:
        print(f"开始执行叮咚买菜每日任务 - 账号: {self.display_name}")
        try:
            return self._execute()
        except ApiError as exc:
            self.last_error = str(exc)
            print(f"账号 [{self.display_name}] 失败: {exc}")
            return False
        except Exception:
            self.last_error = "业务处理异常"
            print(f"账号 [{self.display_name}] 业务处理异常")
            return False

    def _execute(self) -> bool:
        self.client.refresh_location()
        before = self._points("初始")

        ok = True
        if self.skip_sign_in:
            print("已跳过签到")
        elif not self._sign_in(before):
            ok = False

        if self.skip_browse:
            print("已跳过浏览任务")
        elif not self._browse():
            ok = False

        after = self._points("任务后")
        if before is not None and after is not None:
            print(f"本轮积分变化: {before} -> {after} (+{after - before})")

        if self._done:
            print("本轮完成: " + "；".join(self._done))
        if not ok:
            self.last_error = self.last_error or "部分任务未确认完成"
            return False

        summary = "；".join(self._done) or "无任务执行"
        safe_notify(notify, "叮咚买菜每日任务", f"账号 [{self.display_name}] {summary}")
        return True

    def _points(self, label: str) -> int | None:
        try:
            value = self.client.points()
        except ApiError as exc:
            print(f"{label}积分查询失败: {exc}")
            return None
        if value is None:
            print(f"{label}积分未知")
        else:
            print(f"{label}积分: {value}")
        return value

    def _sign_in(self, before: int | None) -> bool:
        try:
            data = self.client.sign_in()
        except ApiError as exc:
            self.last_error = str(exc)
            print(f"签到失败: {exc}")
            return False

        after = self._points("签到后")
        if before is not None and after is not None and after > before:
            message = f"签到 +{after - before} 积分"
        elif before is not None and after is not None and after == before:
            message = "今日已签到（本次未新增积分）"
        else:
            reward = safe_points(data.get("point"))
            message = f"今日已签到（签到奖励 {reward}）" if reward else "今日已签到"
        print(message)
        self._done.append(message)
        return True

    def _browse(self) -> bool:
        try:
            missions = self.client.welfare_missions()
        except ApiError as exc:
            self.last_error = str(exc)
            print(f"任务列表获取失败: {exc}")
            return False

        pending: list[tuple[int, str, str, str]] = []
        claim_only: list[tuple[int, str]] = []
        skipped: list[str] = []
        for mission in missions:
            status = mission.get("status")
            if status != -1:
                continue
            mission_id = mission.get("missionId")
            title = str(mission.get("missionTitle") or "")
            mission_type = str(mission.get("missionType") or "")
            if not isinstance(mission_id, int) or mission_id <= 0:
                skipped.append(title or mission_type or "未知任务")
                continue
            resolved = mission_page_id(mission)
            if resolved is not None:
                page_id, notice_type = resolved
                pending.append((mission_id, title, page_id, notice_type))
            else:
                # 下单/提醒/资料类任务只能领取任务实例，等待 App 内后续动作
                claim_only.append((mission_id, title or mission_type))

        for mission_id, title in claim_only:
            claimed, claim_msg = self.client.claim_mission(mission_id)
            if claimed:
                message = f"{title} 已领取（需在 App 内完成）"
                print(message)
                self._done.append(message)
            else:
                print(f"{title} 领取未成功: {claim_msg}")
            time.sleep(TASK_INTERVAL_SECONDS)

        if skipped:
            print("跳过无任务实例的任务: " + "、".join(skipped))
        if not pending:
            print("没有待完成的浏览任务")
            return True

        failed: list[str] = []
        for mission_id, title, page_id, notice_type in pending:
            print(f"执行任务: {title or mission_id}")
            claimed, claim_msg = self.client.claim_mission(mission_id)
            if not claimed:
                print(f"  领取未成功: {claim_msg}")
            reported, report_msg = self.client.report_mission(
                mission_id,
                page_id=page_id,
                mission_type=notice_type,
                seconds=self.browse_seconds,
            )
            if not reported:
                print(f"  上报未成功: {report_msg}")
            time.sleep(TASK_INTERVAL_SECONDS)

        time.sleep(TASK_INTERVAL_SECONDS)
        try:
            latest = self.client.welfare_missions()
        except ApiError as exc:
            print(f"任务复核失败: {exc}")
            self.last_error = str(exc)
            return False

        done_map = {
            item.get("missionId"): item.get("status")
            for item in latest
            if isinstance(item.get("missionId"), int) and item.get("missionId") > 0
        }
        for mission_id, title, _page_id, _notice_type in pending:
            status = done_map.get(mission_id)
            if status is None or status != -1:
                message = f"{title or mission_id} 完成"
                print(message)
                self._done.append(message)
            else:
                message = f"{title or mission_id} 未完成"
                print(message)
                failed.append(message)

        if failed:
            self.last_error = "任务未完成: " + "、".join(failed)
            return False
        return True


def main() -> int:
    summary = run_account_scripts(__file__, Script, notify_module=notify)
    return summary.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
