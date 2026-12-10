# 叮咚买菜签到与积分任务抓包复核（2026-12-11）

脚本：`qinglong/ddmc_daily_sign.py`
抓包来源：Proxyman iOS 会话（叮咚买菜 App 13.16.1），单日样本。

## 结论

- 整条链路**只依赖 `DDXQSESSID`**，`uid`、`device_id`、`dfp`、`lfp`、`nars`、`sesi` 均非必需（实测省略后接口正常返回）。
- 请求体与请求头里的 `sign` **服务端不校验**：把 body / header 的 `sign` 改成 `deadbeef` 或直接删掉字段，接口仍返回 `code=0`。因此不需要从 IPA 逆出签名算法。
- `app_version` / `api_version` 取抓包值仅用于保持形态一致，改小改大不影响结果。
- 站点信息（`station_id` / `city_number` / `city_name`）由经纬度查询 `location/refresh` 自动得到，不需要手工填写。

## 接口

| 用途 | 方法 路径 |
|---|---|
| 站点解析 | `GET sunquan.api.ddxq.mobi/api/v2/user/location/refresh/` (`latitude`/`longitude`) |
| 积分查询 | `GET user.api.ddxq.mobi/userportal-service/api/v1/user/queryMyPage/` → `assertInfo.pointInfo.value` |
| 每日签到 | `POST sunquan.api.ddxq.mobi/api/v2/user/signin/` → `data.point` |
| 任务列表 | `POST gw.api.ddxq.mobi/promocore-service/client/welfare/center/v1/consult` → `data.pointMissionModule[]` |
| 领取任务实例 | `POST gw.api.ddxq.mobi/promomission-service/mission/search/new/createUserMission` (`missionId`) |
| 浏览上报 | `POST gw.api.ddxq.mobi/promomission-service/mission/notice/v1/notice` (`missionId`/`missionType`/`pageId`/`seconds`) |

`consult` 返回的 `missionId` 是**用户任务实例 id**，会每天变化；直接把同一个值传给 `createUserMission` 与 `notice`。

## 浏览任务的 pageId 映射

| consult `missionType` | `pageId` | notice `missionType` |
|---|---|---|
| `view_cms_page` | 取任务 `link` 的 `uuid` 参数 | `scan` |
| `view_flash_sale` | `PAGE_NEW_FlASHSALE_V3` | `promo_scan` |
| `free_taste` | `NEW_PRODUCT_CHANNEL_TASK` | `scan` |
| `AIdiet_chat` | `AIchat_Page` | `scan` |

任务完成状态：`status == -1` 未完成，`1` 已完成；完成后可能从列表中消失，脚本按「消失或非 -1」判定成功。

## 关键业务码

| code | 含义 | 处理 |
|---|---|---|
| `0` | 成功 | — |
| `1111` / `9007` | 登录态失效 | 重新抓 `DDXQSESSID` |
| `5010` | 上报失败（通常为已完成） | 以 consult 复核为准 |
| `5011` | 该任务已领取 | 继续上报 |
| `2013` | 任务实例不存在或过期 | 重新拉任务列表 |

## 无法纯接口完成的任务

- `order_complete_cumulative`（下单返积分，需真实订单）
- `open_remind_notify`（开启签到提醒，需系统通知权限）
- `complete_person_info`（完善个人信息）
- `lottery_win_point`（抽奖，需翻牌机会）

## 风控变化时的排查顺序

1. 先看返回 `code` 是否变为 `1111`（Cookie 过期）或出现新的校验码。
2. 若接口开始校验 `sign`，需要重新抓包并考虑从 App 二进制（IPA）或 H5 请求层逆出签名算法。
3. 若 `notice` 始终 `5010`，先确认 `missionType` / `pageId` 映射是否随版本变化，再确认 `seconds` 是否需等于任务要求秒数。
