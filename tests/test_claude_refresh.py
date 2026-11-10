import unittest
from unittest.mock import patch

import tray
import usage_api as api


def status(percent=0, error=None, retry_after=None):
    limit = api.Limit(percent, "normal", None, True)
    return api.Status(limit, limit, 0, 0, ok=error is None,
                      error=error, retry_after=retry_after)


class ClaudeRefreshTests(unittest.TestCase):
    def setUp(self):
        patches = [
            patch.object(tray, "_current_service", return_value="claude"),
            patch.object(tray, "_service_status", {"claude": None}),
            patch.object(tray, "_service_sample_ts", {"claude": 0.0}),
            patch.object(tray, "_state", {"status": None}),
            patch.object(tray, "_last_fallback", 0.0),
            patch.object(tray, "_retry_until", 0.0),
            patch.object(tray, "_claude_error", None),
            patch.object(tray, "_claude_error_ts", 0.0),
            patch.object(tray.time, "time", return_value=100000.0),
            patch.object(tray.config, "load", return_value={"poll_seconds": 900}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.cache = patch.object(tray.desktop_cache, "read_latest").start()
        self.addCleanup(patch.stopall)
        self.fetch = patch.object(tray.api, "get_status").start()

    def test_fresh_cache_avoids_api(self):
        self.cache.return_value = (status(12), 300)
        self.assertEqual(tray._fetch_claude().session.percent, 12)
        self.fetch.assert_not_called()

    def test_ten_minute_cache_fetches_and_keeps_newer_api_value(self):
        self.cache.return_value = (status(0), 600)
        self.fetch.return_value = status(25)
        self.assertEqual(tray._fetch_claude().session.percent, 25)
        self.assertEqual(tray._fetch_claude().session.percent, 25)
        self.assertEqual(self.fetch.call_count, 1)

    def test_manual_failure_shows_staleness_and_error_with_old_value(self):
        self.cache.return_value = (status(7), 4 * 3600)
        self.fetch.return_value = status(None, "로그인 필요")
        tray._refresh_now_impl(None)
        self.assertEqual(tray._state["status"].session.percent, 7)
        self.assertIn("오래된 값", tray._tooltip())
        self.assertIn("로그인 필요", tray._tooltip())
        self.assertEqual(tray._service_sample_ts["claude"], 85600)
        tray._fetch_claude()
        self.assertEqual(self.fetch.call_count, 1)

    def test_failure_without_cache_is_visible_and_does_not_date_sample(self):
        self.cache.return_value = None
        self.fetch.return_value = status(None, "로그인 필요")
        tray._refresh_now_impl(None)
        self.assertIn("로그인 필요", tray._tooltip())
        self.assertEqual(tray._service_sample_ts["claude"], 0)
        self.cache.return_value = (status(3), 30)
        self.assertEqual(tray._fetch_claude().session.percent, 3)

    def test_manual_refresh_respects_server_cooldown(self):
        self.cache.return_value = (status(8), 1200)
        self.fetch.return_value = status(None, "HTTP 429", 1800)
        tray._refresh_now_impl(None)
        tray._refresh_now_impl(None)
        self.assertEqual(self.fetch.call_count, 1)
        self.assertIn("30분 후 재시도", tray._mi_update(None))

    def test_new_cache_clears_error_old_cache_does_not(self):
        self.cache.return_value = (status(0), 1200)
        self.fetch.return_value = status(None, "조회 실패")
        tray._fetch_claude()
        tray._fetch_claude()
        self.assertEqual(tray._claude_error, "조회 실패")
        with patch.object(tray.time, "time", return_value=100100):
            self.cache.return_value = (status(9), 10)
            self.assertEqual(tray._fetch_claude().session.percent, 9)
        self.assertIsNone(tray._claude_error)

    def test_success_clears_error_and_manual_updates_poll_timer(self):
        self.cache.return_value = None
        self.fetch.side_effect = [status(None, "HTTP 503"), status(20)]
        tray._refresh_now_impl(None)
        tray._refresh_now_impl(None)
        self.assertIsNone(tray._claude_error)
        self.assertEqual(tray._state["status"].session.percent, 20)
        tray._fetch_claude()
        self.assertEqual(self.fetch.call_count, 2)


if __name__ == "__main__":
    unittest.main()
