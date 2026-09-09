import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import claude_plan
import desktop_cache
import usage_api


class PlanTests(unittest.TestCase):
    def test_plan_and_account_matching(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'account.json'
            with patch.object(claude_plan, 'ACCOUNT_PATH', path):
                self.assertIsNone(claude_plan.read_plan())
                for kind, label in claude_plan.PLAN_NAMES.items():
                    path.write_text(json.dumps({'oauthAccount': {'organizationType': kind, 'organizationUuid': 'a'}}))
                    self.assertEqual(claude_plan.read_plan('a'), label)
                    self.assertIsNone(claude_plan.read_plan('b'))
                path.write_text('{bad')
                self.assertIsNone(claude_plan.read_plan())
                path.write_text('{"oauthAccount":{"organizationType":"unknown"}}')
                self.assertIsNone(claude_plan.read_plan())

    def test_desktop_plan_and_legacy_status(self):
        sample = {'t': 1800000000000, 'org': 'a', 'u': {'fh': 10, 'sd': 2}}
        with patch.object(desktop_cache, '_last_sample_from_tail', return_value=sample), \
             patch.object(claude_plan, 'read_plan', return_value='Pro') as read:
            status, _ = desktop_cache.read_latest()
            self.assertEqual(status.plan, 'Pro')
            read.assert_called_once_with('a')
            data = usage_api.status_to_dict(status)
            self.assertEqual(usage_api.status_from_dict(data).plan, 'Pro')
            del data['plan']
            self.assertIsNone(usage_api.status_from_dict(data).plan)

    def test_menu_and_tooltip_have_no_credit_or_fixed_pro(self):
        import tray
        limit = usage_api.Limit(10, 'normal', None, True)
        status = usage_api.Status(limit, limit, 0, 0, plan='Max')
        with patch.object(tray, '_current_service', return_value='claude'), patch.dict(tray._state, {'status': status}):
            self.assertEqual(tray._mi_plan(None), 'Claude 플랜: Max')
            self.assertIn('Claude 플랜: Max', tray._tooltip())
            self.assertNotIn('크레딧', tray._tooltip())
            self.assertNotIn('(Pro)', tray._tooltip())
