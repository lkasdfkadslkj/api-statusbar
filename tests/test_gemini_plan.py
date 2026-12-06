import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import gemini_api as api
import models
import gemini_cache


class GeminiPlanTests(unittest.TestCase):
    def test_display_name_preferred_and_missing_safe(self):
        self.assertEqual(api.parse_plan({'userStatus': {'userTier': {'name': 'Google AI Pro'}, 'planStatus': {'planInfo': {'planName': 'Pro'}}}}), 'Google AI Pro')
        self.assertEqual(api.parse_plan({'userStatus': {'planStatus': {'planInfo': {'planName': 'Pro'}}}}), 'Pro')
        for data in ({}, {'userStatus': None}, {'userStatus': {'userTier': {'id': 'unknown'}}}):
            self.assertIsNone(api.parse_plan(data))

    def test_optional_plan_failure_and_cache(self):
        with patch.dict(api._ls_cache, {'csrf': 'test', 'port': 1}), patch.object(api.urllib.request, 'urlopen', side_effect=OSError):
            self.assertIsNone(api.fetch_plan())
        quota = {'response': {'groups': [{'displayName': 'Gemini Models', 'buckets': [{'window': '5h', 'remainingFraction': .8}]}]}}
        with patch.object(api, 'fetch_quota_summary', return_value=quota), patch.object(api, 'fetch_plan', return_value=None):
            status = api.get_status()
            self.assertTrue(status.ok)
            self.assertEqual(status.session.percent, 20)
        status.plan = 'Google AI Pro'
        with tempfile.TemporaryDirectory() as directory, patch.object(gemini_cache, 'cache_path', return_value=Path(directory) / 'cache.json'):
            gemini_cache.save_cache(status)
            self.assertEqual(gemini_cache.load_cache()[0].plan, status.plan)

    def test_menu_labels(self):
        import tray
        import codex_api
        with patch.object(tray, '_current_service', return_value='codex'), patch.dict(tray._state, {'status': codex_api.Status(codex_api.Limit(), codex_api.Limit(), plan='plus')}):
            self.assertEqual(tray._mi_plan(None), 'ChatGPT 플랜: Plus')
        status = api.Status(models.none_limit(), models.none_limit(), plan='Google AI Pro')
        with patch.object(tray, '_current_service', return_value='gemini'), patch.dict(tray._state, {'status': status}):
            self.assertEqual(tray._mi_plan(None), 'Gemini 플랜: Google AI Pro')
