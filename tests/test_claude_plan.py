import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import claude_plan
import config
import desktop_cache
import fileio
import taskbar
import usage_api


class PlanTests(unittest.TestCase):
    def setUp(self):
        fileio._json_cache.clear()

    def test_plan_and_organization_uuid_matching(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "account.json"
            with patch.object(claude_plan, "ACCOUNT_PATH", path):
                self.assertIsNone(claude_plan.read_plan())
                for kind, label in claude_plan.PLAN_NAMES.items():
                    fileio._json_cache.clear()
                    path.write_text(
                        json.dumps({"oauthAccount": {"organizationType": kind, "organizationUuid": "org-a"}}),
                        encoding="utf-8",
                    )
                    self.assertEqual(claude_plan.read_plan("org-a"), label)
                    self.assertIsNone(claude_plan.read_plan("org-b"))
                fileio._json_cache.clear()
                path.write_text("{bad", encoding="utf-8")
                self.assertIsNone(claude_plan.read_plan())
                fileio._json_cache.clear()
                path.write_text('{"oauthAccount":{"organizationType":"unknown"}}', encoding="utf-8")
                self.assertIsNone(claude_plan.read_plan())

    def test_desktop_plan_uses_org_uuid(self):
        sample = {"t": 1800000000000, "org": "org-a", "u": {"fh": 10, "sd": 2}}
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "none.json"
            with patch.object(desktop_cache, "STATUSLINE_CACHE_PATH", missing), \
                 patch.object(desktop_cache, "RUNCAT_CACHE_PATH", missing), \
                 patch.object(desktop_cache, "_msix_desktop_cache_paths", return_value=[]), \
                 patch.object(desktop_cache, "_last_sample_from_tail", return_value=sample), \
                 patch.object(claude_plan, "read_plan", return_value="Pro") as read:
                status, _ = desktop_cache.read_latest()
                self.assertEqual(status.plan, "Pro")
                read.assert_called_once_with("org-a")

    def test_tooltip_and_flyout_have_no_credit_or_fixed_pro(self):
        ctrl = taskbar.UsageController()
        limit = usage_api.Limit(10, "normal", None, True)
        status = usage_api.Status(limit, limit, 12.5, 50.0, plan="Max")
        cfg = dict(config.DEFAULTS, service="claude", services=["claude"])
        with patch.object(config, "load", return_value=cfg):
            ctrl.accept(status, 100000.0, "claude")
            ctrl.apply_status(status, "claude")
            self.assertEqual(ctrl.plan_text("claude"), "Claude 플랜: Max")
            tip = ctrl.tooltip()
            self.assertIn("Claude 플랜: Max", tip)
            self.assertNotIn("크레딧", tip)
            self.assertNotIn("(Pro)", tip)


if __name__ == "__main__":
    unittest.main()
