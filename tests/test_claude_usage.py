import unittest
from unittest.mock import patch

import usage_api as api


class WeeklyUsageTests(unittest.TestCase):
    def parse(self, data):
        with patch.object(api, 'fetch_usage', return_value=data), \
             patch.object(api.claude_plan, 'read_plan', return_value='Pro'):
            return api.get_status()

    def test_account_weekly_survives_scoped_entry_in_either_order(self):
        overall = {'kind': 'weekly_all', 'group': 'weekly', 'percent': 17,
                   'scope': None, 'is_active': False,
                   'resets_at': '2026-11-11T00:59:59+00:00'}
        scoped = {'kind': 'weekly_scoped', 'group': 'weekly', 'percent': 0,
                  'scope': {'model': {'display_name': 'Fable'}},
                  'resets_at': '2026-11-11T01:00:00+00:00'}
        for limits in ([overall, scoped], [scoped, overall]):
            with self.subTest(limits=limits):
                s = self.parse({'five_hour': {'utilization': 27},
                                'seven_day': {'utilization': 17}, 'limits': limits})
                self.assertEqual((s.session.percent, s.weekly.percent), (27, 17))
                self.assertEqual(s.weekly.resets_at.isoformat(), overall['resets_at'])
                self.assertFalse(s.weekly.is_active)

    def test_scoped_only_uses_seven_day_without_scoped_metadata(self):
        for scope in (None, {'model': {'display_name': 'Fable'}}):
            s = self.parse({'seven_day': {'utilization': 17,
                                         'resets_at': '2026-11-11T00:59:59Z'},
                            'limits': [{'kind': 'weekly_scoped', 'group': 'weekly',
                                        'percent': 0, 'scope': scope,
                                        'severity': 'critical'}]})
            self.assertEqual(s.weekly.percent, 17)
            self.assertEqual(s.weekly.severity, 'normal')
            self.assertEqual(s.weekly.resets_at.second, 59)

    def test_missing_overall_is_unknown_not_scoped_percent(self):
        s = self.parse({'limits': [{'kind': 'weekly_scoped', 'group': 'weekly',
                                  'percent': 80}]})
        self.assertIsNone(s.weekly.percent)

    def test_legacy_weekly_and_original_seven_day_remain_supported(self):
        self.assertEqual(self.parse({'limits': [{'group': 'weekly',
                                                'percent': 19}]}).weekly.percent, 19)
        self.assertEqual(self.parse({'seven_day': {'utilization': 17}}).weekly.percent, 17)

    def test_explicit_overall_takes_priority_and_preserves_zero(self):
        s = self.parse({'seven_day': {'utilization': 17},
                        'limits': [{'kind': 'weekly_all', 'group': 'weekly',
                                    'percent': 0}, {'group': 'weekly', 'percent': 50}]})
        self.assertEqual(s.weekly.percent, 0)


if __name__ == '__main__':
    unittest.main()
