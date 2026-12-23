from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
QINGLONG_DIR = ROOT / "qinglong"
if str(QINGLONG_DIR) not in sys.path:
    sys.path.insert(0, str(QINGLONG_DIR))

import ddmc_daily_sign as dd


def build_script(account: dict | None = None) -> dd.Script:
    return dd.Script(account or {"cookie": "DDXQSESSID=mock_session"})


class DdmcHelpersTests(unittest.TestCase):
    def test_parse_cookie_accepts_full_cookie_and_bare_value(self):
        self.assertEqual(dd.parse_cookie("DDXQSESSID=abc123"), "abc123")
        self.assertEqual(dd.parse_cookie("abc123"), "abc123")
        self.assertEqual(
            dd.parse_cookie("other=1; DDXQSESSID=abc123; tracking=zzz"), "abc123"
        )
        self.assertEqual(dd.parse_cookie({"DDXQSESSID": "abc123"}), "abc123")

    def test_parse_cookie_rejects_invalid_input(self):
        self.assertEqual(dd.parse_cookie(""), "")
        self.assertEqual(dd.parse_cookie("other=1"), "")
        self.assertEqual(dd.parse_cookie("DDXQSESSID="), "")
        self.assertEqual(dd.parse_cookie("DDXQSESSID=a\r\nb"), "")

    def test_safe_points_strict(self):
        self.assertEqual(dd.safe_points("140"), 140)
        self.assertEqual(dd.safe_points(0), 0)
        self.assertIsNone(dd.safe_points(True))
        self.assertIsNone(dd.safe_points("-1"))
        self.assertIsNone(dd.safe_points(None))
        self.assertIsNone(dd.safe_points("abc"))

    def test_sign_payload_is_stable_and_order_independent(self):
        first = dd.sign_payload({"a": 1, "b": 2, "sign": "ignored"})
        second = dd.sign_payload({"b": 2, "a": 1})
        self.assertEqual(first, second)
        self.assertEqual(len(first), 32)

    def test_mission_page_id_resolves_supported_types(self):
        cms = {
            "missionType": "view_cms_page",
            "link": "https://cms.api.ddxq.mobi/cms-service/client/page/v1/getPageInfo?uuid=d5d71e97cba74087&missionId=1",
        }
        self.assertEqual(dd.mission_page_id(cms), ("d5d71e97cba74087", "scan"))

        flash = {"missionType": "view_flash_sale", "link": ""}
        self.assertEqual(
            dd.mission_page_id(flash), ("PAGE_NEW_FlASHSALE_V3", "promo_scan")
        )

        taste = {
            "missionType": "free_taste",
            "link": "ddxq://rn/entry?entry=NewProductChannelV2",
        }
        self.assertEqual(
            dd.mission_page_id(taste), ("NEW_PRODUCT_CHANNEL_TASK", "scan")
        )

        ai_chat = {"missionType": "AIdiet_chat", "link": "ddxq://ddmc/web/aichat"}
        self.assertEqual(dd.mission_page_id(ai_chat), ("AIchat_Page", "scan"))

    def test_mission_page_id_ignores_unknown_and_broken_links(self):
        self.assertIsNone(
            dd.mission_page_id({"missionType": "order_complete_cumulative"})
        )
        self.assertIsNone(
            dd.mission_page_id(
                {"missionType": "view_cms_page", "link": "https://x/y?missionId=1"}
            )
        )


def mission(
    mission_id: int,
    mission_type: str,
    title: str,
    link: str = "",
    status: int = -1,
) -> dict:
    return {
        "missionId": mission_id,
        "missionType": mission_type,
        "missionTitle": title,
        "link": link,
        "status": status,
        "rewardPoint": 10,
    }


class DdmcScriptFlowTests(unittest.TestCase):
    def _client(self, script: dd.Script, **overrides) -> MagicMock:
        client = MagicMock()
        client.points.side_effect = overrides.get("points", [100, 100, 100])
        client.sign_in.return_value = {"point": 5}
        client.welfare_missions.side_effect = overrides.get("missions", [[], []])
        client.claim_mission.return_value = (True, "领取成功")
        client.report_mission.return_value = (True, "上报成功")
        script.client = client
        return client

    @patch.object(dd.notify, "send")
    @patch.object(dd.time, "sleep")
    def test_completes_sign_in_and_browse_missions(self, _sleep, _notify):
        script = build_script()
        before = [
            mission(
                111,
                "view_cms_page",
                "浏览品质之爱页10秒",
                "https://cms.api.ddxq.mobi/x?uuid=abc",
            ),
            mission(222, "view_flash_sale", "浏览今日疯抢页10秒"),
        ]
        after = [
            mission(111, "view_cms_page", "浏览品质之爱页10秒", status=1),
        ]
        client = self._client(
            script,
            points=[100, 105, 125],
            missions=[before, after],
        )

        self.assertTrue(script.run())
        _notify.assert_not_called()
        self.assertEqual(client.points.call_count, 3)
        self.assertEqual(client.claim_mission.call_count, 2)
        self.assertEqual(client.report_mission.call_count, 2)
        first_report = client.report_mission.call_args_list[0].kwargs
        self.assertEqual(first_report["page_id"], "abc")
        self.assertEqual(first_report["mission_type"], "scan")
        self.assertEqual(first_report["seconds"], dd.DEFAULT_BROWSE_SECONDS)
        second_report = client.report_mission.call_args_list[1].kwargs
        self.assertEqual(second_report["page_id"], "PAGE_NEW_FlASHSALE_V3")
        self.assertEqual(second_report["mission_type"], "promo_scan")

    @patch.object(dd.notify, "send")
    @patch.object(dd.time, "sleep")
    def test_pending_mission_after_report_fails(self, _sleep, _notify):
        script = build_script()
        before = [mission(111, "view_cms_page", "浏览活动页", "https://x?uuid=abc")]
        after = [mission(111, "view_cms_page", "浏览活动页", status=-1)]
        self._client(script, points=[100, 100, 100], missions=[before, after])

        self.assertFalse(script.run())
        self.assertIn("未完成", script.last_error or "")

    @patch.object(dd.notify, "send")
    @patch.object(dd.time, "sleep")
    def test_claim_rejected_still_reports_and_succeeds_when_verified(
        self, _sleep, _notify
    ):
        script = build_script()
        before = [mission(111, "free_taste", "浏览新品活动页10秒")]
        self._client(script, points=[100, 100, 110], missions=[before, []])
        script.client.claim_mission.return_value = (False, "领取失败(5000)")

        self.assertTrue(script.run())

    @patch.object(dd.notify, "send")
    @patch.object(dd.time, "sleep")
    def test_claim_only_mission_is_claimed_without_report(self, _sleep, _notify):
        script = build_script()
        before = [
            mission(999, "order_complete_cumulative", "每买1件最高得300积分"),
        ]
        client = self._client(script, points=[100, 100, 100], missions=[before, []])
        script.client.claim_mission.return_value = (True, "已领取")

        self.assertTrue(script.run())
        client.claim_mission.assert_called_once_with(999)
        client.report_mission.assert_not_called()
        self.assertTrue(any("已领取" in item for item in script._done))

    @patch.object(dd.notify, "send")
    @patch.object(dd.time, "sleep")
    def test_claim_only_mission_without_instance_is_skipped(self, _sleep, _notify):
        script = build_script()
        before = [
            mission(-123, "open_remind_notify", "开启签到提醒"),
            mission(0, "complete_person_info", "完善个人信息"),
        ]
        client = self._client(script, points=[100, 100, 100], missions=[before, []])

        self.assertTrue(script.run())
        client.claim_mission.assert_not_called()

    @patch.object(dd.notify, "send")
    @patch.object(dd.time, "sleep")
    def test_claim_only_failure_does_not_fail_run(self, _sleep, _notify):
        script = build_script()
        before = [mission(999, "order_complete_cumulative", "下单任务")]
        self._client(script, points=[100, 100, 100], missions=[before, []])
        script.client.claim_mission.return_value = (False, "没有找到要执行的任务实例")

        self.assertTrue(script.run())

    @patch.object(dd.notify, "send")
    @patch.object(dd.time, "sleep")
    def test_no_pending_tasks_succeeds(self, _sleep, _notify):
        script = build_script()
        self._client(script, points=[100, 100, 100], missions=[[], []])
        self.assertTrue(script.run())

    @patch.object(dd.notify, "send")
    @patch.object(dd.time, "sleep")
    def test_login_expired_fails_with_clear_error(self, _sleep, _notify):
        script = build_script()
        self._client(script)
        expired = dd.ApiError("登录态已失效，请重新抓取 Cookie", 1111)
        script.client.points.side_effect = expired
        script.client.sign_in.side_effect = expired

        self.assertFalse(script.run())
        self.assertIn("登录态已失效", script.last_error or "")

    def test_cookie_missing_raises(self):
        with self.assertRaises(ValueError):
            dd.Script({"cookie": "other=1"})

    def test_skip_flags_respected(self):
        script = build_script(
            {"cookie": "DDXQSESSID=abc", "skip_sign_in": "true", "skip_browse": "true"}
        )
        client = MagicMock()
        client.points.side_effect = [100, 100]
        script.client = client

        with patch.object(dd.notify, "send"):
            self.assertTrue(script.run())
        client.sign_in.assert_not_called()
        client.welfare_missions.assert_not_called()


if __name__ == "__main__":
    unittest.main()
