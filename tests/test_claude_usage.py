import unittest
from unittest.mock import patch

import claude_plan
import usage_api as api


class ClaudeUsageTests(unittest.TestCase):
    def _mock_status(self, payload):
        with patch.object(api, "fetch_usage", return_value=payload), \
             patch.object(claude_plan, "read_plan", return_value="Max"):
            return api.get_status()

    def test_weekly_all_not_overwritten_by_weekly_scoped_regardless_of_order(self):
        # weekly_scoped가 weekly_all 뒤에 와도 전체 주간 한도(42%)가 유지되어야 한다.
        payload_after = {
            "limits": [
                {"group": "session", "percent": 18, "severity": "normal", "resets_at": "2027-01-02T10:00:00Z", "is_active": True},
                {"group": "weekly", "kind": "weekly_all", "scope": None, "percent": 42, "severity": "normal", "resets_at": "2027-01-08T00:00:00Z", "is_active": True},
                {"group": "weekly", "kind": "weekly_scoped", "scope": "sonnet", "percent": 95, "severity": "critical", "resets_at": "2027-01-08T00:00:00Z", "is_active": True},
            ],
            "five_hour": {"utilization": 18},
            "seven_day": {"utilization": 42},
        }
        s1 = self._mock_status(payload_after)
        self.assertTrue(s1.ok)
        self.assertEqual(s1.SERVICE, "claude")
        self.assertEqual(s1.session.percent, 18)
        self.assertEqual(s1.weekly.percent, 42)
        self.assertEqual(s1.plan, "Max")

        # 순서가 반대(scoped 먼저, all 나중)여도 동일하게 42% 추출
        payload_before = dict(payload_after, limits=list(reversed(payload_after["limits"])))
        s2 = self._mock_status(payload_before)
        self.assertEqual(s2.weekly.percent, 42)

    def test_legacy_seven_day_fallback_and_zero_percent_preserved(self):
        payload = {
            "five_hour": {"utilization": 0, "resets_at": "2027-01-02T10:00:00Z"},
            "seven_day": {"utilization": 0, "resets_at": "2027-01-08T00:00:00Z"},
            "limits": [
                {"group": "weekly", "kind": "weekly_scoped", "scope": "opus", "percent": 80},
            ],
        }
        s = self._mock_status(payload)
        self.assertTrue(s.ok)
        self.assertEqual(s.session.percent, 0)
        self.assertEqual(s.weekly.percent, 0)

    def test_status_dict_roundtrip(self):
        payload = {
            "five_hour": {"utilization": 33, "resets_at": "2027-01-02T10:00:00Z"},
            "seven_day": {"utilization": 67, "resets_at": "2027-01-08T00:00:00Z"},
        }
        s = self._mock_status(payload)
        d = api.status_to_dict(s)
        restored = api.status_from_dict(d)
        self.assertIsInstance(restored, api.Status)
        self.assertEqual(restored.session.percent, 33)
        self.assertEqual(restored.weekly.percent, 67)
        self.assertEqual(restored.plan, "Max")
        self.assertEqual(restored.session.resets_at, s.session.resets_at)


if __name__ == "__main__":
    unittest.main()
