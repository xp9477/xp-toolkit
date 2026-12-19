"""
name: 比亚迪 App 每日签到
cron: 12 8 * * *
description: 比亚迪 App（王朝等品牌 H5 签到页）每日自动签到。先查签到日历，已签跳过；未签则提交签到并复查日历确认

env:
- `byd_daily_sign`: JSON 对象、JSON 数组或每行一个 JSON。字段说明：
  - `super_id`: 必需，比亚迪账号固定 superId（即 App 登录态 / 埋点里的 user_id、puid）
  - `name`: 可选，账号备注（不填则显示 superId 尾号）
  - `app_channel`: 可选，H5 渠道号，默认 `99`
  - `brand`: 可选，品牌路径，默认 `dynasty`（王朝）
  - `version`: 可选，请求头 App 版本号，默认 `580`（9.18.0）
  - `community_aes_key`: 可选，覆盖内置的客户端 AES-256 密钥（Base64）

示例：
- `{"super_id": "123456789012345678", "name": "我的比亚迪"}`
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import string
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

CURRENT_DIR = Path(__file__).resolve().parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

import notify
from common import require_fields, run_account_scripts, safe_notify

GATEWAY_ORIGIN = "https://common-platform-h5-gateway.bydauto.com"
API_BASE = f"{GATEWAY_ORIGIN}/platform-h5"
ORIGIN = "bydcustomscheme://common-cache-h5.bydauto.com"
USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
)

# H5 网关 auth/getEncryptedToken 使用的 RSA-OAEP(SHA-256) 生产公钥
RSA_PUBLIC_KEY_B64 = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAwYHSWHiEoGObt6d9mKXc"
    "/y9n2vxZA0I05UJESD1CgnW8Qajg4jhpRE8Sr25W5zuN0ldTHxiGOWQHty/YpkzN"
    "TiWIbCxmQqyvP/eWJA5DYOl1KV+ftN1dpZNU/mQN7hZrjgFSqPAtICNT1tLQoSCo"
    "C7CocjDJaA693V6zbGFPRyG3iUMje329rz4S/B2fXxvYMKIaaWt/ehP+GWts2yzP"
    "vHHu0gXBp7IskMKCCAANC+8EnqgbkDaCzHO4KPj20X54eMYbP+PANEITFNSlqQTH"
    "NEA4kZMb/bUYqIZmefd3jAIMVDi3JhuolSAX/LLLkHYnpc+nXkbPS6vv/6ozc6Id"
    "dQIDAQAB"
)

# App 内置常量：JniConfig.getCommunityAesKeyRelease()（release 渠道）
DEFAULT_COMMUNITY_AES_KEY = "6RUDAGfi7QTmpzQmgUee0rpmljpwJQoxoUgyXhbwtsQ="
DEFAULT_APP_CHANNEL = "99"
DEFAULT_BRAND = "dynasty"
DEFAULT_CLIENT_VERSION = "580"
REQUEST_TIMEOUT = 15

TOKEN_PATH = "auth/getEncryptedToken"
SIGN_CALENDAR_PATH = "commonUc/activity/sign/getSignCalendar"
SIGN_IN_PATH = "commonUc/activity/sign/signIn"

CODE_SUCCESS = 200
CODE_UNAUTHORIZED = 401
CODE_TOKEN_EXPIRED = 4010

_REQUEST_ID_CHARS = string.ascii_lowercase + string.digits


class ApiError(RuntimeError):
    """网关接口调用失败。"""

    def __init__(self, message: str, code: Any = None):
        super().__init__(message)
        self.code = code


def as_int(value: Any) -> int | None:
    """把服务端可能返回的数字字符串转成 int。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def as_bool(value: Any) -> bool:
    """严格解析服务端布尔值。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return False


def make_request_id() -> str:
    """生成与 H5 端一致的 x-request-id。"""
    suffix = "".join(secrets.choice(_REQUEST_ID_CHARS) for _ in range(16))
    return f"ios-h5-{suffix}"


def iter_calendar_cells(calendar: Any) -> list[dict[str, Any]]:
    """把按周分组的签到日历拍平为日期单元格列表。"""
    cells: list[dict[str, Any]] = []
    if not isinstance(calendar, list):
        return cells
    for group in calendar:
        if isinstance(group, list):
            cells.extend(item for item in group if isinstance(item, dict))
        elif isinstance(group, dict):
            cells.append(group)
    return cells


def find_calendar_cell(calendar: Any, day: str) -> dict[str, Any] | None:
    """按日期查找日历单元格。"""
    if not day:
        return None
    for cell in iter_calendar_cells(calendar):
        if str(cell.get("sign_date") or "").strip() == day:
            return cell
    return None


def format_duration(value: int | None) -> str:
    """格式化连续签到天数。"""
    return f"连续签到 {value} 天" if value is not None and value >= 0 else ""


class BydH5Client:
    """比亚迪 platform-h5 网关客户端。

    会话流程：
    1. 客户端生成随机 AES-256 key，用 RSA-OAEP 公钥加密后换取 encryptedToken；
    2. 业务请求体用该 AES key 进行 AES-256-GCM 加密，x-h5-token 传 encryptedToken；
    3. originClientInfo.encryptedInfo 为 AES-256-GCM(客户端内置 key, superId)。
    """

    def __init__(
        self,
        super_id: str,
        *,
        app_channel: str = DEFAULT_APP_CHANNEL,
        brand: str = DEFAULT_BRAND,
        version: str = DEFAULT_CLIENT_VERSION,
        community_aes_key_b64: str = DEFAULT_COMMUNITY_AES_KEY,
        session: requests.Session | None = None,
    ):
        self.super_id = super_id
        self.app_channel = app_channel
        self.brand = brand
        self.version = version

        try:
            info_key = base64.b64decode(community_aes_key_b64, validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError("community_aes_key 不是有效的 Base64") from exc
        if len(info_key) != 32:
            raise ValueError("community_aes_key 解码后必须为 32 字节")
        self._info_cipher = AESGCM(info_key)
        try:
            self._rsa_key = serialization.load_der_public_key(
                base64.b64decode(RSA_PUBLIC_KEY_B64)
            )
        except ValueError as exc:
            raise ApiError("内置 RSA 公钥无效") from exc

        self.session = session or requests.Session()
        self.session.trust_env = False
        self._token = ""
        self._token_expire_at = 0.0
        self._payload_cipher: AESGCM | None = None

    # ---------- 加密与请求头 ----------

    def _base_headers(self, token: str) -> dict[str, str]:
        return {
            "content-type": "application/json",
            "x-timestamp": str(int(time.time() * 1000)),
            "accept": "*/*",
            "version": self.version,
            "x-client-type": "ios",
            "origin": ORIGIN,
            "x-h5-token": token,
            "user-agent": USER_AGENT,
            "x-request-id": make_request_id(),
            "commonapp": "1",
            "accept-language": "zh-CN,zh-Hans;q=0.9",
        }

    def make_encrypted_info(self) -> str:
        """生成 originClientInfo.encryptedInfo：AES-GCM(iv || ciphertext || tag)。"""
        iv = os.urandom(12)
        ciphertext = self._info_cipher.encrypt(iv, self.super_id.encode("utf-8"), None)
        return base64.b64encode(iv + ciphertext).decode("ascii")

    def _seal_payload(self, plaintext: str) -> str:
        if self._payload_cipher is None:
            raise ApiError("会话尚未初始化")
        iv = os.urandom(12)
        ciphertext = self._payload_cipher.encrypt(iv, plaintext.encode("utf-8"), None)
        return base64.b64encode(iv + ciphertext).decode("ascii")

    def _decode_response(self, response: Any) -> dict[str, Any]:
        if response.status_code != 200:
            raise ApiError(f"网关 HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError("网关返回了非 JSON 响应") from exc
        if not isinstance(payload, dict):
            raise ApiError("网关响应格式异常")

        encrypted = payload.get("encryptedData")
        if encrypted:
            if self._payload_cipher is None or not isinstance(encrypted, str):
                raise ApiError("网关响应密文无法解密")
            try:
                raw = base64.b64decode(encrypted, validate=True)
                if len(raw) < 28:
                    raise ValueError("ciphertext too short")
                plain = self._payload_cipher.decrypt(raw[:12], raw[12:], None)
                decoded = json.loads(plain.decode("utf-8"))
            except (InvalidTag, ValueError, UnicodeDecodeError) as exc:
                raise ApiError("网关响应解密失败") from exc
            if not isinstance(decoded, dict):
                raise ApiError("网关响应明文格式异常")
            return decoded
        return payload

    # ---------- 会话 ----------

    def _start_session(self) -> None:
        """用 RSA-OAEP 交换一次性 AES key，换取 encryptedToken。"""
        aes_key = os.urandom(32)
        key_text = base64.b64encode(aes_key).decode("ascii").encode("utf-8")
        try:
            encrypted_key = self._rsa_key.encrypt(
                key_text,
                padding.OAEP(
                    mgf=padding.MGF1(algorithm=hashes.SHA256()),
                    algorithm=hashes.SHA256(),
                    label=None,
                ),
            )
        except ValueError as exc:
            raise ApiError("会话密钥加密失败") from exc

        body = json.dumps(
            {"encryptedAesKey": base64.b64encode(encrypted_key).decode("ascii")},
            separators=(",", ":"),
        )
        try:
            response = self.session.post(
                f"{API_BASE}/{TOKEN_PATH}",
                headers=self._base_headers(""),
                data=body.encode("utf-8"),
                timeout=REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            raise ApiError("获取会话令牌失败：网络请求异常") from exc

        payload = self._decode_response(response)
        ret = as_int(payload.get("ret"))
        if ret != CODE_SUCCESS:
            message = str(payload.get("msg") or "").strip() or f"ret={ret}"
            raise ApiError(f"获取会话令牌失败：{message}", ret)
        data = payload.get("data")
        if not isinstance(data, dict) or not data.get("encryptedToken"):
            raise ApiError("获取会话令牌失败：响应缺少 encryptedToken")

        self._token = str(data["encryptedToken"])
        self._payload_cipher = AESGCM(aes_key)
        expire_ms = as_int(data.get("expireAt"))
        if expire_ms and expire_ms > 0:
            self._token_expire_at = expire_ms / 1000
        else:
            ttl = as_int(data.get("ttl"))
            self._token_expire_at = time.time() + (ttl if ttl and ttl > 0 else 1800)

    def _ensure_token(self) -> None:
        if (
            not self._token
            or self._payload_cipher is None
            or time.time() > self._token_expire_at - 60
        ):
            self._start_session()

    # ---------- 业务接口 ----------

    def _post_business(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        path = f"{self.brand}/{endpoint}"
        for attempt in range(2):
            self._ensure_token()
            origin_client_info = json.dumps(
                {
                    "encryptedInfo": self.make_encrypted_info(),
                    "appChannel": self.app_channel,
                },
                separators=(",", ":"),
            )
            payload: dict[str, Any] = {
                "originClientInfo": origin_client_info,
                "needLogin": 1,
                **params,
            }
            plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            body = json.dumps(
                {"encryptedData": self._seal_payload(plaintext)},
                separators=(",", ":"),
            )
            try:
                response = self.session.post(
                    f"{API_BASE}/{path}",
                    headers=self._base_headers(self._token),
                    data=body.encode("utf-8"),
                    timeout=REQUEST_TIMEOUT,
                )
            except requests.RequestException as exc:
                raise ApiError(f"请求 {endpoint} 失败：网络请求异常") from exc

            data = self._decode_response(response)
            ret = as_int(data.get("ret"))
            if ret == CODE_TOKEN_EXPIRED and attempt == 0:
                # 令牌过期：丢弃旧会话，重新换 key/token 后重试一次
                self._token = ""
                self._token_expire_at = 0.0
                self._payload_cipher = None
                continue
            return data
        raise ApiError("会话令牌刷新后仍然过期", CODE_TOKEN_EXPIRED)

    def _ensure_success(self, payload: dict[str, Any], action: str) -> dict[str, Any]:
        ret = as_int(payload.get("ret"))
        if ret != CODE_SUCCESS:
            message = str(payload.get("msg") or "").strip() or f"ret={ret}"
            if ret == CODE_UNAUTHORIZED:
                message = f"{message}（superId 可能已失效或账号已升级）"
            raise ApiError(f"{action}失败：{message}", ret)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ApiError(f"{action}失败：响应 data 格式异常")
        return data

    def get_sign_calendar(self) -> dict[str, Any]:
        payload = self._post_business(SIGN_CALENDAR_PATH, {})
        return self._ensure_success(payload, "查询签到日历")

    def sign_in(self) -> dict[str, Any]:
        payload = self._post_business(SIGN_IN_PATH, {"date": "", "isCard": "0"})
        return self._ensure_success(payload, "签到")


class Script:
    """比亚迪 App 每日签到。"""

    def __init__(self, account: dict[str, Any]):
        require_fields(account, "super_id")
        raw_super_id = account.get("super_id")
        if isinstance(raw_super_id, bool):
            raise ValueError("super_id 格式无效")
        self.super_id = str(raw_super_id).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", self.super_id):
            raise ValueError("super_id 格式无效")

        self.display_name = str(
            account.get("name") or f"比亚迪账号(尾号{self.super_id[-4:]})"
        ).strip()
        app_channel = str(account.get("app_channel") or DEFAULT_APP_CHANNEL).strip()
        if not app_channel or len(app_channel) > 32:
            raise ValueError("app_channel 格式无效")
        brand = str(account.get("brand") or DEFAULT_BRAND).strip()
        if not re.fullmatch(r"[a-z]{2,16}", brand):
            raise ValueError("brand 格式无效")
        version = str(account.get("version") or DEFAULT_CLIENT_VERSION).strip()
        if not version.isdigit():
            raise ValueError("version 必须为数字")
        aes_key = str(
            account.get("community_aes_key") or DEFAULT_COMMUNITY_AES_KEY
        ).strip()

        self.client = BydH5Client(
            self.super_id,
            app_channel=app_channel,
            brand=brand,
            version=version,
            community_aes_key_b64=aes_key,
        )
        self.last_error: str | None = None

    def run(self) -> bool:
        print(f"开始执行比亚迪每日签到 - 账号: {self.display_name}")
        try:
            return self._execute()
        except ApiError as exc:
            self.last_error = str(exc)
            print(f"账号 [{self.display_name}] 签到失败: {exc}")
            return False
        except requests.RequestException:
            self.last_error = "网络请求异常"
            print(f"账号 [{self.display_name}] 签到失败: 网络请求异常")
            return False

    def _execute(self) -> bool:
        calendar_data = self.client.get_sign_calendar()
        today = str(calendar_data.get("today") or "").strip()
        if not today:
            today = datetime.now().strftime("%Y-%m-%d")

        cell = find_calendar_cell(calendar_data.get("calendar"), today)
        if cell is not None and as_bool(cell.get("is_sign")):
            duration = as_int(calendar_data.get("durationDays"))
            reward = as_int(calendar_data.get("todayIntegral"))
            parts = [f"今日({today})已签到"]
            duration_text = format_duration(duration)
            if duration_text:
                parts.append(duration_text)
            if reward is not None and reward > 0:
                parts.append(f"今日积分 +{reward}")
            message = "，".join(parts)
            print(message)
            self._notify_success(message)
            return True

        print(f"今日({today})尚未签到，提交签到...")
        sign_data = self.client.sign_in()
        duplicate = as_bool(sign_data.get("duplicate"))
        integral = as_int(sign_data.get("integral"))
        duration = as_int(sign_data.get("durationDays"))

        # 复查日历，只有服务端确认今天已签才算成功
        checked = self.client.get_sign_calendar()
        check_day = str(checked.get("today") or today).strip() or today
        check_cell = find_calendar_cell(checked.get("calendar"), check_day)
        if check_cell is None or not as_bool(check_cell.get("is_sign")):
            raise ApiError("签到后复查日历未显示已签到，未确认成功")

        if duration is None:
            duration = as_int(checked.get("durationDays"))
        duration_text = format_duration(duration)
        if duplicate:
            message = f"今日({today})已签到（服务端返回重复签到）"
            if duration_text:
                message += f"，{duration_text}"
        else:
            message = f"签到成功，获得 {integral if integral is not None else 0} 积分"
            if duration_text:
                message += f"，{duration_text}"
        print(message)
        self._notify_success(message)
        return True

    def _notify_success(self, message: str) -> None:
        safe_notify(
            notify,
            "比亚迪每日签到",
            f"账号 [{self.display_name}] {message}",
        )


def main() -> int:
    summary = run_account_scripts(__file__, Script, notify_module=notify)
    return summary.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
