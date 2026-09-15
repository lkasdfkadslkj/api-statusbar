import threading
import unittest
from unittest.mock import Mock, patch

import desktop_cache
import taskbar
import usage_api as api


def status(percent):
    return api.Status(api.Limit(percent, "normal", None, True),
                      api.Limit(percent, "normal", None, True), 0, 0)


class ClaudeRefreshTests(unittest.TestCase):
    def setUp(self):
        self.bar = b = taskbar.TaskbarBar.__new__(taskbar.TaskbarBar)
        b.cfg = {"poll_seconds": 900}
        b._service = "claude"
        b._lock = threading.Lock()
        b._claude_refresh_lock = threading.Lock()
        b._last_fallback = b._retry_until = 0
        b._service_status = dict.fromkeys(taskbar.SERVICES)
        b._service_sample_ts = dict.fromkeys(taskbar.SERVICES, 0)
        b._good = b._err = None
        b._stale = False
        b.root = Mock()
        b._redraw = Mock()
        self.now = self.enterContext(patch.object(taskbar.time, "time", return_value=100000))
        self.cache = self.enterContext(patch.object(desktop_cache, "read_latest", return_value=None))
        self.fetch = self.enterContext(patch.object(api, "get_status", return_value=status(80)))
        self.enterContext(patch.object(taskbar.config, "save_cache"))

    def test_old_desktop_sample_does_not_replace_api_result(self):
        self.cache.return_value = (status(10), 7200)
        self.bar._worker_once_claude(900)
        self.now.return_value += 20
        self.bar._worker_once_claude(900)
        self.assertEqual(self.bar._good.session.percent, 80)
        self.fetch.assert_called_once()

    def test_new_desktop_sample_is_applied(self):
        self.bar._worker_once_claude(900)
        self.now.return_value += 20
        self.cache.return_value = (status(90), 5)
        self.bar._worker_once_claude(900)
        self.assertEqual(self.bar._good.session.percent, 90)

    def test_all_entry_points_share_cooldown_lock_and_interval(self):
        b = self.bar
        calls = (b._fetch_latest_silent, lambda: b._worker_once_claude(900),
                 b._refresh_now_claude)
        b._retry_until = 101000
        for call in calls:
            call()
        self.fetch.assert_not_called()
        b._retry_until = 0
        b._claude_refresh_lock.acquire()
        try:
            for call in calls:
                call()
        finally:
            b._claude_refresh_lock.release()
        self.fetch.assert_not_called()
        for call in calls[:2]:
            call()
        self.fetch.assert_called_once()

    def test_manual_refresh_bypasses_automatic_interval(self):
        self.bar._worker_once_claude(900)
        self.now.return_value += 1
        self.fetch.return_value = status(95)
        self.bar._refresh_now_claude()
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(self.bar._good.session.percent, 95)

    def test_manual_refresh_fetches_even_with_fresh_desktop_cache(self):
        self.cache.return_value = (status(10), 30)
        self.bar._refresh_now_claude()
        self.fetch.assert_called_once()
        self.assertEqual(self.bar._good.session.percent, 80)

    def test_429_without_retry_after_blocks_manual_until_cooldown_expires(self):
        failure = status(None)
        failure.ok, failure.error = False, "HTTP 429"
        self.fetch.return_value = failure
        self.bar._refresh_now_claude()
        self.now.return_value += 1
        self.bar._refresh_now_claude()
        self.fetch.assert_called_once()
        self.assertIn("대기중", self.bar._flash_text)
        self.now.return_value += 900
        self.fetch.return_value = status(90)
        self.bar._refresh_now_claude()
        self.assertEqual(self.fetch.call_count, 2)

    def test_first_failure_is_visible_and_last_good_is_retained(self):
        failure = status(None)
        failure.ok, failure.error = False, "토큰 만료"
        self.fetch.return_value = failure
        self.bar._fetch_latest_silent()
        self.assertTrue(self.bar._stale)
        self.assertEqual(self.bar._err, "토큰 만료")
        old = self.bar._good = status(30)
        self.now.return_value += 900
        self.bar._worker_once_claude(900)
        self.assertIs(self.bar._good, old)

    def test_cooldown_survives_switch_during_request(self):
        def fetch():
            self.bar._service = "codex"
            s = status(None)
            s.ok, s.error, s.retry_after = False, "HTTP 429", 1800
            return s
        self.fetch.side_effect = fetch
        self.bar._fetch_latest_silent()
        self.assertEqual(self.bar._retry_until, 101800)
        self.assertIsNone(self.bar._err)


class DesktopResetTests(unittest.TestCase):
    def test_sample_without_reset_does_not_invent_one(self):
        sample = {"t": 1789120800000, "u": {"fh": 25, "sd": 30}}
        with patch.object(desktop_cache, "_last_sample_from_tail", return_value=sample):
            s, _ = desktop_cache.read_latest()
        self.assertEqual(s.session.percent, 25)
        self.assertIsNone(s.session.resets_at)
        self.assertIsNone(s.weekly.resets_at)
