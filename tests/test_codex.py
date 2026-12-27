import unittest
from unittest.mock import patch

import codex_api as api


def window(pct, minutes):
    return {'usedPercent': pct, 'windowDurationMins': minutes, 'resetsAt': 1800000000}


class UsageTests(unittest.TestCase):
    def test_prefers_codex_bucket_and_maps_durations(self):
        data = {'rateLimits': {'primary': window(99, 300)},
                'rateLimitsByLimitId': {'codex': {'primary': window(2, 10080),
                                                'secondary': window(15, 300), 'planType': 'plus'},
                                       'other': {'primary': window(88, 300)}}}
        s = api.parse_usage(data)
        self.assertEqual((s.session.percent, s.weekly.percent, s.plan), (15, 2, 'plus'))

    def test_legacy_and_unknown_windows(self):
        s = api.parse_usage({'rateLimits': {'primary': window(0, 300)}})
        self.assertEqual(s.session.percent, 0)
        self.assertIsNone(s.weekly.percent)
        s = api.parse_usage({'rateLimits': {'primary': window(10, 15)}})
        self.assertIsNone(s.session.percent)

    def test_missing_codex_is_not_another_bucket(self):
        with self.assertRaises(ValueError):
            api.parse_usage({'rateLimitsByLimitId': {'other': {}}, 'rateLimits': {}})

    def test_invalid_percentage(self):
        for pct in (float('nan'), True, '20'):
            with self.assertRaises(ValueError):
                api.parse_usage({'rateLimits': {'primary': window(pct, 300)}})

    def test_cache_and_failure_backoff(self):
        with patch.object(api, '_last_status', None), patch.object(api, '_next_fetch', 0), \
             patch.object(api, '_backoff', 30), patch.object(api, 'fetch_usage') as fetch:
            fetch.return_value = {'rateLimits': {'primary': window(15, 300)}}
            self.assertTrue(api.get_status().ok)
            api.get_status()
            self.assertEqual(fetch.call_count, 1)
            fetch.side_effect = OSError('private diagnostic')
            failed = api.get_status(force=True)
            self.assertFalse(failed.ok)
            self.assertNotIn('private', failed.error)
            api.get_status(force=True)
            self.assertEqual(fetch.call_count, 2)

    def test_service_switch_discards_inflight_response(self):
        import tray
        status = api.parse_usage({'rateLimits': {'primary': window(15, 300)}})
        tray._fetch_context.service = 'codex'
        try:
            with patch.object(tray, '_current_service', return_value='gemini'), \
                 patch.dict(tray._state, {'status': None}), \
                 patch.dict(tray._service_status, {'claude': None, 'gemini': None, 'codex': None}), \
                 patch.dict(tray._service_display_status, {'claude': None, 'gemini': None, 'codex': None}), \
                 patch.dict(tray._service_sample_ts, {'claude': 0.0, 'gemini': 0.0, 'codex': 0.0}):
                tray._apply_status(None, status)
                self.assertIsNone(tray._state['status'])
                tray._accept(status, 12345)
                self.assertIs(tray._service_status['codex'], status)
                self.assertIsNone(tray._service_status['gemini'])
        finally:
            del tray._fetch_context.service


if __name__ == '__main__':
    unittest.main()
